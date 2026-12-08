"""Read-only, digest-bound inventory of provider-data retention state.

This module never reads provider payload bytes and never deletes data.  It gives an
operator an exact, fail-closed inventory to review before any separately authorized
retention disposition is designed or executed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from typing import Iterable, Mapping
from uuid import UUID

from sqlalchemy import Connection, text

from hope.application.market_data.lab_import import validate_lab_database_name
from hope.infrastructure.market_data.provider_rights import (
    provider_rights_review_sha256,
    validate_provider_rights_storage_authorization,
)
from hope.infrastructure.repositories.market_data_manifest import (
    manifest_evidence,
    manifest_file_evidence,
    manifest_provider_rights_review,
    manifest_storage_authorization,
    manifest_universe_version_id,
    validate_manifest_membership,
)
from hope.infrastructure.market_data.storage_authorization import (
    market_data_storage_authorization_sha256,
)


_DIGEST = re.compile(r"[0-9a-f]{64}")
_PROVIDER_FIELDS = frozenset(
    {"provider_evidence", "provider_rights_review", "storage_authorization"}
)


def _utc(value: object) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("MARKET_DATA_RETENTION_EVALUATED_AT_INVALID")
    return value.astimezone(UTC)


def _canonical_sha256(value: object) -> str:
    try:
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("MARKET_DATA_RETENTION_MANIFEST_INVALID") from error
    return hashlib.sha256(encoded).hexdigest()


def build_provider_retention_inventory(
    *,
    database_name: str,
    database_oid: int,
    evaluated_at: datetime,
    unmanifested_bar_dataset_count: int,
    rows: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    """Validate manifest metadata and build a non-authorizing retention inventory."""
    database_name = validate_lab_database_name(database_name)
    if type(database_oid) is not int or not 0 < database_oid <= 4_294_967_295:
        raise ValueError("MARKET_DATA_RETENTION_DATABASE_OID_INVALID")
    evaluated_at = _utc(evaluated_at)
    if (
        type(unmanifested_bar_dataset_count) is not int
        or unmanifested_bar_dataset_count < 0
    ):
        raise ValueError("MARKET_DATA_RETENTION_UNMANIFESTED_COUNT_INVALID")
    if unmanifested_bar_dataset_count:
        raise ValueError("MARKET_DATA_RETENTION_UNMANIFESTED_BARS")
    if isinstance(rows, (str, bytes, Mapping)):
        raise TypeError("MARKET_DATA_RETENTION_ROWS_INVALID")

    datasets: list[dict[str, object]] = []
    non_provider_count = 0
    seen: set[UUID] = set()
    for row in rows:
        if not isinstance(row, Mapping) or set(row) != {
            "dataset_version_id",
            "manifest_hash",
            "manifest",
            "persisted_universe_version_id",
            "persisted_universe_pit_certified",
            "persisted_universe_declared_member_count",
            "persisted_universe_members",
            "immutable",
            "vintage_label",
            "bar_count",
            "dataset_pit_certified",
            "dataset_source",
            "bar_keys",
        }:
            raise ValueError("MARKET_DATA_RETENTION_ROW_INVALID")
        dataset_version_id = row["dataset_version_id"]
        if not isinstance(dataset_version_id, UUID) or dataset_version_id in seen:
            raise ValueError("MARKET_DATA_RETENTION_DATASET_ID_INVALID")
        seen.add(dataset_version_id)
        manifest_hash = row["manifest_hash"]
        manifest = row["manifest"]
        if (
            type(manifest_hash) is not str
            or _DIGEST.fullmatch(manifest_hash) is None
            or type(manifest) is not dict
            or not hmac.compare_digest(manifest_hash, _canonical_sha256(manifest))
        ):
            raise ValueError("MARKET_DATA_RETENTION_MANIFEST_DIGEST_MISMATCH")
        present = _PROVIDER_FIELDS.intersection(manifest)
        if not present:
            non_provider_count += 1
            continue
        if present != _PROVIDER_FIELDS:
            raise ValueError("MARKET_DATA_RETENTION_PROVIDER_CONTEXT_INCOMPLETE")
        if row["immutable"] is not True or row["vintage_label"] != "sealed":
            raise ValueError("MARKET_DATA_RETENTION_PROVIDER_DATASET_NOT_SEALED")
        if row["dataset_pit_certified"] is not True:
            raise ValueError("MARKET_DATA_RETENTION_DATASET_NOT_PIT_CERTIFIED")
        bar_count = row["bar_count"]
        if type(bar_count) is not int or bar_count < 0:
            raise ValueError("MARKET_DATA_RETENTION_BAR_COUNT_INVALID")

        try:
            evidence = manifest_file_evidence(manifest)
            review = manifest_provider_rights_review(manifest)
            authorization = manifest_storage_authorization(manifest)
            if evidence is None or review is None or authorization is None:
                raise ValueError("MARKET_DATA_RETENTION_PROVIDER_CONTEXT_INCOMPLETE")
            validate_provider_rights_storage_authorization(review, authorization)
            declared_universe_version_id = manifest_universe_version_id(manifest)
            expected_keys, _ = manifest_evidence(
                manifest,
                expected_source=evidence.source,
            )
        except (TypeError, ValueError) as error:
            raise ValueError("MARKET_DATA_RETENTION_PROVIDER_CONTEXT_INVALID") from error
        if row["persisted_universe_version_id"] != declared_universe_version_id:
            raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_VERSION_MISMATCH")
        if row["persisted_universe_pit_certified"] is not True:
            raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_NOT_PIT_CERTIFIED")
        declared_member_count = row["persisted_universe_declared_member_count"]
        if type(declared_member_count) is not int or declared_member_count < 0:
            raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_CARDINALITY_INVALID")
        persisted_members = row["persisted_universe_members"]
        if type(persisted_members) is not tuple:
            raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_MEMBERS_INVALID")
        memberships: dict[UUID, tuple[datetime | None, datetime | None]] = {}
        canonical_members: list[dict[str, str | None]] = []
        for member in persisted_members:
            if type(member) is not tuple or len(member) != 3:
                raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_MEMBERS_INVALID")
            instrument_id, valid_from, valid_to = member
            if not isinstance(instrument_id, UUID) or instrument_id in memberships:
                raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_MEMBERS_INVALID")
            try:
                normalized_from = None if valid_from is None else _utc(valid_from)
                normalized_to = None if valid_to is None else _utc(valid_to)
            except ValueError as error:
                raise ValueError(
                    "MARKET_DATA_RETENTION_UNIVERSE_MEMBERS_INVALID"
                ) from error
            if (
                normalized_from is not None
                and normalized_to is not None
                and normalized_from >= normalized_to
            ):
                raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_MEMBERS_INVALID")
            memberships[instrument_id] = (normalized_from, normalized_to)
            canonical_members.append(
                {
                    "instrument_id": str(instrument_id),
                    "valid_from": (
                        None if normalized_from is None else normalized_from.isoformat()
                    ),
                    "valid_to": (
                        None if normalized_to is None else normalized_to.isoformat()
                    ),
                }
            )
        if len(memberships) != declared_member_count:
            raise ValueError("MARKET_DATA_RETENTION_UNIVERSE_CARDINALITY_MISMATCH")
        try:
            validate_manifest_membership(expected_keys, memberships=memberships)
        except (TypeError, ValueError) as error:
            raise ValueError(
                "MARKET_DATA_RETENTION_UNIVERSE_MEMBERSHIP_MISMATCH"
            ) from error
        canonical_members.sort(key=lambda member: str(member["instrument_id"]))
        try:
            authorization.authorize(
                evidence,
                evaluated_at=evidence.observed_at,
            )
        except (TypeError, ValueError) as error:
            raise ValueError(
                "MARKET_DATA_RETENTION_ACQUISITION_NOT_AUTHORIZED"
            ) from error
        if evidence.observed_at > evaluated_at:
            raise ValueError("MARKET_DATA_RETENTION_EVIDENCE_FROM_FUTURE")
        if (
            row["dataset_source"] != evidence.source
            or not hmac.compare_digest(review.source, evidence.source)
            or not hmac.compare_digest(evidence.source, authorization.source)
            or not hmac.compare_digest(
                evidence.provider_contract_sha256,
                authorization.provider_contract_sha256,
            )
        ):
            raise ValueError("MARKET_DATA_RETENTION_PROVIDER_CONTEXT_INVALID")
        if len(expected_keys) != bar_count:
            raise ValueError("MARKET_DATA_RETENTION_COVERAGE_MISMATCH")
        bar_keys = row["bar_keys"]
        if type(bar_keys) is not tuple:
            raise ValueError("MARKET_DATA_RETENTION_BAR_KEYS_INVALID")
        actual_keys: set[tuple[UUID, datetime]] = set()
        canonical_keys: list[dict[str, str]] = []
        for key in bar_keys:
            if type(key) is not tuple or len(key) != 2:
                raise ValueError("MARKET_DATA_RETENTION_BAR_KEYS_INVALID")
            instrument_id, event_time = key
            if not isinstance(instrument_id, UUID):
                raise ValueError("MARKET_DATA_RETENTION_BAR_KEYS_INVALID")
            try:
                normalized = _utc(event_time)
            except ValueError as error:
                raise ValueError("MARKET_DATA_RETENTION_BAR_KEYS_INVALID") from error
            normalized_key = (instrument_id, normalized)
            if normalized_key in actual_keys:
                raise ValueError("MARKET_DATA_RETENTION_BAR_KEYS_DUPLICATE")
            actual_keys.add(normalized_key)
            canonical_keys.append(
                {
                    "instrument_id": str(instrument_id),
                    "event_time": normalized.isoformat(),
                }
            )
        if len(actual_keys) != bar_count or actual_keys != expected_keys:
            raise ValueError("MARKET_DATA_RETENTION_COVERAGE_MISMATCH")
        canonical_keys.sort(
            key=lambda key: (key["instrument_id"], key["event_time"])
        )

        expired = evaluated_at >= authorization.retain_until
        datasets.append(
            {
                "dataset_version_id": str(dataset_version_id),
                "universe_version_id": str(declared_universe_version_id),
                "universe_declared_member_count": declared_member_count,
                "universe_membership_sha256": _canonical_sha256(canonical_members),
                "manifest_sha256": manifest_hash,
                "provider_rights_review_sha256": provider_rights_review_sha256(review),
                "storage_authorization_sha256": (
                    market_data_storage_authorization_sha256(authorization)
                ),
                "source": authorization.source,
                "market": review.market,
                "retain_until": authorization.retain_until.isoformat(),
                "bar_count": bar_count,
                "logical_bar_keys_sha256": _canonical_sha256(canonical_keys),
                "retention_state": (
                    "DISPOSITION_REQUIRES_APPROVAL"
                    if expired
                    else "RETAIN_UNTIL_DEADLINE"
                ),
            }
        )

    datasets.sort(key=lambda item: str(item["dataset_version_id"]))
    report: dict[str, object] = {
        "schema": "hope.provider-retention-inventory.v6",
        "database_name": database_name,
        "database_oid": database_oid,
        "evaluated_at": evaluated_at.isoformat(),
        "provider_dataset_count": len(datasets),
        "expired_provider_dataset_count": sum(
            item["retention_state"] == "DISPOSITION_REQUIRES_APPROVAL"
            for item in datasets
        ),
        "non_provider_dataset_count": non_provider_count,
        "unmanifested_bar_dataset_count": unmanifested_bar_dataset_count,
        "datasets": datasets,
        "provider_payload_bytes_read": 0,
        "database_mutation": False,
        "deletion_authority": False,
        "paper_authority": False,
        "live_enabled": False,
    }
    report["inventory_sha256"] = _canonical_sha256(report)
    return report


def inspect_provider_retention(
    connection: Connection,
    *,
    expected_database_name: str,
    expected_database_oid: int,
) -> dict[str, object]:
    """Read canonical LAB metadata under a read-only transaction and inventory it."""
    if not isinstance(connection, Connection):
        raise TypeError("MARKET_DATA_RETENTION_CONNECTION_REQUIRED")
    expected_database_name = validate_lab_database_name(expected_database_name)
    if (
        type(expected_database_oid) is not int
        or not 0 < expected_database_oid <= 4_294_967_295
    ):
        raise ValueError("MARKET_DATA_RETENTION_DATABASE_OID_INVALID")
    if connection.in_transaction():
        raise ValueError("MARKET_DATA_RETENTION_TRANSACTION_MUST_BE_OWNED")
    with connection.begin():
        connection.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
        connection.execute(text("SET LOCAL search_path TO pg_catalog, public"))
        actual_database_name: str = connection.execute(
            text("SELECT pg_catalog.current_database()")
        ).scalar_one()
        if actual_database_name != expected_database_name:
            raise ValueError("MARKET_DATA_RETENTION_DATABASE_IDENTITY_MISMATCH")
        actual_database_oid: int = connection.execute(
            text(
                "SELECT d.oid FROM pg_catalog.pg_database AS d "
                "WHERE d.datname = pg_catalog.current_database()"
            )
        ).scalar_one()
        if actual_database_oid != expected_database_oid:
            raise ValueError("MARKET_DATA_RETENTION_DATABASE_OID_MISMATCH")
        evaluated_at: datetime = connection.execute(
            text("SELECT pg_catalog.clock_timestamp()")
        ).scalar_one()
        unmanifested_bar_dataset_count: int = connection.execute(
            text(
                "SELECT count(*) FROM ("
                "SELECT DISTINCT b.dataset_version_id FROM public.market_bars b "
                "LEFT JOIN public.market_data_coverage_manifests m "
                "ON m.dataset_version_id=b.dataset_version_id "
                "WHERE m.dataset_version_id IS NULL"
                ") AS unmanifested_bar_datasets"
            )
        ).scalar_one()
        manifest_rows = connection.execute(
            text(
                "SELECT m.dataset_version_id, m.manifest_hash, m.manifest, "
                "m.universe_version_id AS persisted_universe_version_id, "
                "uv.pit_certified AS persisted_universe_pit_certified, "
                "uv.declared_member_count "
                "AS persisted_universe_declared_member_count, "
                "dv.immutable, dv.vintage_label, d.source AS dataset_source, "
                "d.pit_certified AS dataset_pit_certified, "
                "(SELECT count(*) FROM public.market_bars b "
                " WHERE b.dataset_version_id=m.dataset_version_id) AS bar_count "
                "FROM public.market_data_coverage_manifests m "
                "JOIN public.dataset_versions dv "
                "ON dv.dataset_version_id=m.dataset_version_id "
                "JOIN public.datasets d ON d.dataset_id=dv.dataset_id "
                "JOIN public.universe_versions uv "
                "ON uv.universe_version_id=m.universe_version_id "
                "ORDER BY m.dataset_version_id"
            )
        ).mappings().all()
        bar_key_rows = connection.execute(
            text(
                "SELECT b.dataset_version_id, b.instrument_id, b.event_time "
                "FROM public.market_bars b "
                "JOIN public.market_data_coverage_manifests m "
                "ON m.dataset_version_id=b.dataset_version_id "
                "ORDER BY b.dataset_version_id, b.instrument_id, b.event_time"
            )
        ).mappings().all()
        universe_member_rows = connection.execute(
            text(
                "SELECT m.dataset_version_id, um.instrument_id, "
                "um.valid_from, um.valid_to "
                "FROM public.market_data_coverage_manifests m "
                "JOIN public.universe_members um "
                "ON um.universe_version_id=m.universe_version_id "
                "ORDER BY m.dataset_version_id, um.instrument_id"
            )
        ).mappings().all()
        bar_keys_by_dataset: dict[UUID, list[tuple[UUID, datetime]]] = {}
        for bar_key_row in bar_key_rows:
            dataset_version_id = bar_key_row["dataset_version_id"]
            if not isinstance(dataset_version_id, UUID):
                raise ValueError("MARKET_DATA_RETENTION_DATASET_ID_INVALID")
            bar_keys_by_dataset.setdefault(dataset_version_id, []).append(
                (bar_key_row["instrument_id"], bar_key_row["event_time"])
            )
        universe_members_by_dataset: dict[
            UUID, list[tuple[UUID, datetime | None, datetime | None]]
        ] = {}
        for member_row in universe_member_rows:
            dataset_version_id = member_row["dataset_version_id"]
            if not isinstance(dataset_version_id, UUID):
                raise ValueError("MARKET_DATA_RETENTION_DATASET_ID_INVALID")
            universe_members_by_dataset.setdefault(dataset_version_id, []).append(
                (
                    member_row["instrument_id"],
                    member_row["valid_from"],
                    member_row["valid_to"],
                )
            )
        rows: list[dict[str, object]] = []
        for manifest_row in manifest_rows:
            row = dict(manifest_row)
            dataset_version_id = row["dataset_version_id"]
            if not isinstance(dataset_version_id, UUID):
                raise ValueError("MARKET_DATA_RETENTION_DATASET_ID_INVALID")
            row["bar_keys"] = tuple(bar_keys_by_dataset.get(dataset_version_id, ()))
            row["persisted_universe_members"] = tuple(
                universe_members_by_dataset.get(dataset_version_id, ())
            )
            rows.append(row)
        return build_provider_retention_inventory(
            database_name=actual_database_name,
            database_oid=actual_database_oid,
            evaluated_at=evaluated_at,
            unmanifested_bar_dataset_count=unmanifested_bar_dataset_count,
            rows=rows,
        )
