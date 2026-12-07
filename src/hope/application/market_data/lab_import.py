"""Atomic LAB-only ingestion of an independently pinned provider export."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import Connection, text

from hope.application.market_data.export_qualification_receipt import (
    market_data_export_qualification_sha256,
    validate_market_data_export_qualification_receipt,
)
from hope.infrastructure.market_data.file_provider import (
    MarketDataFileEvidence,
    VerifiedCsvMarketDataProvider,
)
from hope.infrastructure.market_data.lifecycle import (
    ingest_and_seal_market_data_windows,
)
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_sha256,
    validate_provider_rights_storage_authorization,
)
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_sha256,
)
from hope.infrastructure.repositories.market_bars import SqlAlchemyMarketBarSink
from hope.infrastructure.repositories.market_data_finalizer import (
    SqlAlchemyMarketDataVersionFinalizer,
)
from hope.infrastructure.repositories.market_data_manifest import (
    SqlAlchemyMarketDataCoverageManifestRepository,
    build_market_data_manifest,
    manifest_evidence,
    manifest_provider_rights_review,
    manifest_universe_version_id,
    validate_manifest_file_evidence,
    validate_manifest_provider_rights_review,
    validate_manifest_storage_authorization,
)

_LAB_DATABASE = re.compile(r"hope_[a-z0-9_]*(?:lab|test|recovery)[a-z0-9_]*")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MARKET_EXCHANGES = {
    "INDIA": frozenset({"NSE", "BSE"}),
    "USA": frozenset({"NYSE", "NASDAQ", "AMEX", "ARCA"}),
}
_IMPORT_RECEIPT_V4_FIELDS = frozenset(
    {
        "schema",
        "database_name",
        "dataset_version_id",
        "universe_version_id",
        "manifest_sha256",
        "provider_payload_sha256",
        "provider_contract_sha256",
        "storage_authorization_sha256",
        "qualification_receipt_sha256",
        "retain_until",
        "display_permitted",
        "authorization_started_at",
        "authorization_committed_at",
        "bar_count",
        "sealed",
        "paper_authority",
        "release_admission",
        "live_enabled",
    }
)
_IMPORT_RECEIPT_FIELDS = _IMPORT_RECEIPT_V4_FIELDS | {
    "provider_rights_review_sha256",
}
_BOUND_MANIFEST_FIELDS = {
    "version",
    "universe_version_id",
    "windows",
    "provider_evidence",
    "provider_rights_review",
    "storage_authorization",
}
_BOUND_WINDOW_FIELDS = {
    "source",
    "start",
    "end",
    "interval_seconds",
    "instruments",
}
_BOUND_INSTRUMENT_FIELDS = {"source_symbol", "instrument_id"}


def _authorization_time(connection: Connection) -> datetime:
    """Use the database clock that governs the importing transaction."""
    value: object = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("MARKET_DATA_STORAGE_EVALUATED_AT_INVALID")
    return value.astimezone(UTC)


def validate_lab_database_name(value: object) -> str:
    """Require an explicit non-production database identity."""
    if value == "hope":
        raise ValueError("MARKET_DATA_PRODUCTION_DATABASE_FORBIDDEN")
    if type(value) is not str or _LAB_DATABASE.fullmatch(value) is None:
        raise ValueError("MARKET_DATA_LAB_DATABASE_NAME_REQUIRED")
    return value


def _canonical_lab_import_binding(receipt: Mapping[str, object]) -> bytes:
    fields = (
        _IMPORT_RECEIPT_V4_FIELDS
        if receipt.get("schema") == "hope.lab-market-data-import.v4"
        else _IMPORT_RECEIPT_FIELDS
    )
    return json.dumps(
        {field: receipt[field] for field in sorted(fields)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def validate_lab_import_receipt(value: object) -> dict[str, object]:
    """Validate a bounded LAB receipt and its unsigned canonical binding."""
    if type(value) is not dict:
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    schema = value.get("schema")
    if schema == "hope.lab-market-data-import.v5":
        fields = _IMPORT_RECEIPT_FIELDS
    elif schema == "hope.lab-market-data-import.v4":
        fields = _IMPORT_RECEIPT_V4_FIELDS
    else:
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    expected = fields | {"import_binding_sha256"}
    if set(value) != expected:
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    receipt = dict(value)
    validate_lab_database_name(receipt["database_name"])
    for field in ("dataset_version_id", "universe_version_id"):
        raw = receipt[field]
        if type(raw) is not str or str(UUID(raw)) != raw:
            raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    for field in (
        "manifest_sha256",
        "provider_payload_sha256",
        "provider_contract_sha256",
        "storage_authorization_sha256",
        "qualification_receipt_sha256",
        "import_binding_sha256",
    ):
        if type(receipt[field]) is not str or _DIGEST.fullmatch(receipt[field]) is None:
            raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    if schema == "hope.lab-market-data-import.v5":
        digest = receipt["provider_rights_review_sha256"]
        if type(digest) is not str or _DIGEST.fullmatch(digest) is None:
            raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    times: dict[str, datetime] = {}
    for field in (
        "retain_until",
        "authorization_started_at",
        "authorization_committed_at",
    ):
        raw = receipt[field]
        if type(raw) is not str:
            raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as error:
            raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID") from error
        if parsed.tzinfo is None or parsed.utcoffset() is None or parsed.isoformat() != raw:
            raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
        times[field] = parsed.astimezone(UTC)
    if not (
        times["authorization_started_at"]
        <= times["authorization_committed_at"]
        < times["retain_until"]
    ):
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_TIME_INVALID")
    if type(receipt["bar_count"]) is not int or receipt["bar_count"] <= 0:
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    if type(receipt["display_permitted"]) is not bool:
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_INVALID")
    if (
        receipt["sealed"] is not True
        or receipt["paper_authority"] is not False
        or receipt["release_admission"] is not False
        or receipt["live_enabled"] is not False
    ):
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_AUTHORITY_INVALID")
    actual = hashlib.sha256(_canonical_lab_import_binding(receipt)).hexdigest()
    if not hmac.compare_digest(actual, receipt["import_binding_sha256"]):
        raise ValueError("MARKET_DATA_LAB_IMPORT_RECEIPT_BINDING_INVALID")
    return receipt


def validate_bound_lab_import_receipt(
    value: object,
    *,
    expected_database_name: str,
    expected_dataset_version_id: UUID,
    expected_universe_version_id: UUID,
    evidence: MarketDataFileEvidence,
    storage_authorization: MarketDataStorageAuthorization,
    qualification_receipt: Mapping[str, object],
    persisted_manifest: Mapping[str, object],
) -> dict[str, object]:
    """Bind an import receipt to the exact separately reviewed authority.

    ``import_binding_sha256`` is deliberately an unsigned canonical checksum.
    It detects accidental or unreviewed mutation only while an independently
    trusted expected digest is retained.  This contextual verifier prevents a
    caller from treating a recomputed self-checksum as proof of provider,
    display, retention, database, or qualification authority.
    """
    receipt = validate_lab_import_receipt(value)
    expected_database_name = validate_lab_database_name(expected_database_name)
    if not isinstance(expected_dataset_version_id, UUID):
        raise TypeError("MARKET_DATA_LAB_DATASET_VERSION_ID_REQUIRED")
    if not isinstance(expected_universe_version_id, UUID):
        raise TypeError("MARKET_DATA_LAB_UNIVERSE_VERSION_ID_REQUIRED")
    if type(evidence) is not MarketDataFileEvidence:
        raise TypeError("MARKET_DATA_LAB_EVIDENCE_REQUIRED")
    if type(storage_authorization) is not MarketDataStorageAuthorization:
        raise TypeError("MARKET_DATA_STORAGE_AUTHORIZATION_REQUIRED")
    qualification = validate_market_data_export_qualification_receipt(
        qualification_receipt
    )
    if type(persisted_manifest) is not dict or set(persisted_manifest) != (
        _BOUND_MANIFEST_FIELDS
    ):
        raise ValueError("MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH")
    windows = persisted_manifest.get("windows")
    if type(windows) is not list or not windows:
        raise ValueError("MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH")
    for window in windows:
        if type(window) is not dict or set(window) != _BOUND_WINDOW_FIELDS:
            raise ValueError("MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH")
        instruments = window.get("instruments")
        if type(instruments) is not list or not instruments or any(
            type(instrument) is not dict
            or set(instrument) != _BOUND_INSTRUMENT_FIELDS
            for instrument in instruments
        ):
            raise ValueError("MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH")
    try:
        manifest_keys, _ = manifest_evidence(
            persisted_manifest, expected_source=evidence.source
        )
        if manifest_universe_version_id(persisted_manifest) != (
            expected_universe_version_id
        ):
            raise ValueError("MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH")
        validate_manifest_file_evidence(persisted_manifest, evidence)
        declared_review = manifest_provider_rights_review(persisted_manifest)
        validate_manifest_provider_rights_review(
            persisted_manifest, declared_review
        )
        validate_manifest_storage_authorization(
            persisted_manifest, storage_authorization
        )
        if declared_review is None:
            raise ValueError("PROVIDER_RIGHTS_REVIEW_REQUIRED")
        validate_provider_rights_storage_authorization(
            declared_review,
            storage_authorization,
        )
    except (TypeError, ValueError) as error:
        raise ValueError(
            "MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH"
        ) from error
    if len(manifest_keys) != qualification["bar_count"]:
        raise ValueError("MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH")
    canonical_manifest = json.dumps(
        persisted_manifest, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    persisted_manifest_sha256 = hashlib.sha256(canonical_manifest).hexdigest()
    qualification_manifest = dict(persisted_manifest)
    qualification_manifest.pop("provider_rights_review")
    qualification_manifest.pop("storage_authorization")
    qualification_manifest_sha256 = hashlib.sha256(
        json.dumps(
            qualification_manifest, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    if qualification["manifest_sha256"] != qualification_manifest_sha256:
        raise ValueError("MARKET_DATA_LAB_IMPORT_MANIFEST_CONTEXT_MISMATCH")

    expected = {
        "database_name": expected_database_name,
        "dataset_version_id": str(expected_dataset_version_id),
        "universe_version_id": str(expected_universe_version_id),
        "provider_payload_sha256": evidence.payload_sha256,
        "provider_contract_sha256": evidence.provider_contract_sha256,
        "storage_authorization_sha256": (
            market_data_storage_authorization_sha256(storage_authorization)
        ),
        "qualification_receipt_sha256": (
            market_data_export_qualification_sha256(qualification)
        ),
        "retain_until": storage_authorization.retain_until.isoformat(),
        "display_permitted": storage_authorization.display_permitted,
        "bar_count": qualification["bar_count"],
        "manifest_sha256": persisted_manifest_sha256,
    }
    if receipt["schema"] == "hope.lab-market-data-import.v5":
        expected["provider_rights_review_sha256"] = (
            provider_rights_review_sha256(declared_review)
        )
    if any(
        receipt[field] != expected_value
        for field, expected_value in expected.items()
    ):
        raise ValueError("MARKET_DATA_LAB_IMPORT_CONTEXT_MISMATCH")
    if (
        qualification["source"] != evidence.source
        or qualification["universe_version_id"] != str(expected_universe_version_id)
        or qualification["payload_sha256"] != evidence.payload_sha256
        or qualification["provider_contract_sha256"]
        != evidence.provider_contract_sha256
        or qualification["observed_at"] != evidence.observed_at.isoformat()
        or storage_authorization.source != evidence.source
        or storage_authorization.provider_contract_sha256
        != evidence.provider_contract_sha256
    ):
        raise ValueError("MARKET_DATA_LAB_IMPORT_CONTEXT_MISMATCH")

    for field in ("authorization_started_at", "authorization_committed_at"):
        evaluated_at = datetime.fromisoformat(str(receipt[field]))
        storage_authorization.authorize(evidence, evaluated_at=evaluated_at)
    return receipt


def ingest_verified_export_to_lab(
    connection: Connection,
    *,
    expected_database_name: str,
    dataset_version_id: UUID,
    universe_version_id: UUID,
    requests: tuple[MarketDataRequest, ...],
    identity_map: Mapping[tuple[str, str], UUID],
    export_path: str | Path,
    evidence: MarketDataFileEvidence,
    provider_rights_review: ProviderRightsReview,
    storage_authorization: MarketDataStorageAuthorization,
    qualification_receipt: Mapping[str, object],
) -> dict[str, object]:
    """Commit one verified export in an existing LAB staging version.

    This function owns the root transaction. Permission is checked using the
    PostgreSQL transaction clock both before provider bytes are read and
    immediately before the transaction commits. A caller-owned transaction is
    refused so a successful return cannot remain provisional past the retention
    deadline, and callers cannot inject a stale authorization clock.
    """
    if not isinstance(connection, Connection):
        raise TypeError("MARKET_DATA_LAB_CONNECTION_REQUIRED")
    expected_database_name = validate_lab_database_name(expected_database_name)
    if not isinstance(dataset_version_id, UUID):
        raise TypeError("MARKET_DATA_LAB_DATASET_VERSION_ID_REQUIRED")
    if not isinstance(universe_version_id, UUID):
        raise TypeError("MARKET_DATA_LAB_UNIVERSE_VERSION_ID_REQUIRED")
    if type(requests) is not tuple or not requests:
        raise TypeError("MARKET_DATA_LAB_REQUEST_PLAN_REQUIRED")
    if type(evidence) is not MarketDataFileEvidence:
        raise TypeError("MARKET_DATA_LAB_EVIDENCE_REQUIRED")
    if type(provider_rights_review) is not ProviderRightsReview:
        raise TypeError("PROVIDER_RIGHTS_REVIEW_REQUIRED")
    if type(storage_authorization) is not MarketDataStorageAuthorization:
        raise TypeError("MARKET_DATA_STORAGE_AUTHORIZATION_REQUIRED")
    validate_provider_rights_storage_authorization(
        provider_rights_review,
        storage_authorization,
    )
    qualification = validate_market_data_export_qualification_receipt(
        qualification_receipt
    )
    if connection.in_transaction():
        raise ValueError("MARKET_DATA_LAB_TRANSACTION_MUST_BE_OWNED")
    expected_windows = [
        {
            "start": request.start.astimezone(UTC).isoformat(),
            "end": request.end.astimezone(UTC).isoformat(),
            "interval_seconds": int(request.interval.total_seconds()),
        }
        for request in requests
    ]
    expected_manifest = build_market_data_manifest(
        universe_version_id,
        requests,
        identity_map=identity_map,
        provider_evidence=evidence,
    )
    expected_manifest_sha256 = hashlib.sha256(
        json.dumps(expected_manifest, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    expected_bar_count = sum(request.expected_count for request in requests)
    expected_instrument_ids = {
        identity_map[(request.source, source_symbol)]
        for request in requests
        for source_symbol in request.source_symbols
    }
    if (
        qualification["source"] != evidence.source
        or qualification["universe_version_id"] != str(universe_version_id)
        or qualification["payload_sha256"] != evidence.payload_sha256
        or qualification["provider_contract_sha256"]
        != evidence.provider_contract_sha256
        or qualification["manifest_sha256"] != expected_manifest_sha256
        or qualification["bar_count"] != expected_bar_count
        or qualification["window_count"] != len(requests)
        or qualification["windows"] != expected_windows
        or qualification["observed_at"] != evidence.observed_at.isoformat()
    ):
        raise ValueError("MARKET_DATA_QUALIFICATION_RECEIPT_MISMATCH")

    provider = VerifiedCsvMarketDataProvider(
        export_path,
        evidence,
        request_plan=requests,
    )
    receipt: dict[str, object]
    with connection.begin():
        authorization_started_at = _authorization_time(connection)
        storage_authorization.authorize(
            evidence,
            evaluated_at=authorization_started_at,
        )
        actual_database_name: str = connection.execute(
            text("SELECT current_database()")
        ).scalar_one()
        if actual_database_name == "hope":
            raise ValueError("MARKET_DATA_PRODUCTION_DATABASE_FORBIDDEN")
        if actual_database_name != expected_database_name:
            raise ValueError("MARKET_DATA_LAB_DATABASE_IDENTITY_MISMATCH")

        instruments = connection.execute(
            text(
                "SELECT instrument_id, exchange FROM instruments "
                "WHERE instrument_id = ANY(:instrument_ids)"
            ),
            {"instrument_ids": list(expected_instrument_ids)},
        ).all()
        exchanges = {row.instrument_id: row.exchange for row in instruments}
        if set(exchanges) != expected_instrument_ids or any(
            exchange not in _MARKET_EXCHANGES[provider_rights_review.market]
            for exchange in exchanges.values()
        ):
            raise ValueError("PROVIDER_RIGHTS_MARKET_SCOPE_MISMATCH")

        SqlAlchemyMarketDataCoverageManifestRepository(connection).declare(
            dataset_version_id,
            universe_version_id,
            requests,
            identity_map=identity_map,
            provider_evidence=evidence,
            provider_rights_review=provider_rights_review,
            storage_authorization=storage_authorization,
        )
        batches = ingest_and_seal_market_data_windows(
            provider,
            SqlAlchemyMarketBarSink(connection),
            SqlAlchemyMarketDataVersionFinalizer(connection),
            dataset_version_id,
            requests,
            identity_map=identity_map,
            provider_rights_review=provider_rights_review,
            storage_authorization=storage_authorization,
        )
        result = (
            connection.execute(
                text(
                    "SELECT dv.immutable, dv.vintage_label, m.manifest_hash, "
                    "m.manifest, "
                    "(SELECT count(*) FROM market_bars b "
                    " WHERE b.dataset_version_id=dv.dataset_version_id) AS bar_count "
                    "FROM dataset_versions dv "
                    "JOIN market_data_coverage_manifests m "
                    "ON m.dataset_version_id=dv.dataset_version_id "
                    "WHERE dv.dataset_version_id=:dataset_version_id"
                ),
                {"dataset_version_id": dataset_version_id},
            )
            .mappings()
            .one()
        )
        expected_bar_count = sum(len(batch.bars) for batch in batches)
        if (
            result["immutable"] is not True
            or result["vintage_label"] != "sealed"
            or result["bar_count"] != expected_bar_count
        ):
            raise ValueError("MARKET_DATA_LAB_POSTCONDITION_FAILED")
        authorization_committed_at = _authorization_time(connection)
        if authorization_committed_at < authorization_started_at:
            raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_CLOCK_REGRESSED")
        storage_authorization.authorize(
            evidence,
            evaluated_at=authorization_committed_at,
        )
        receipt = {
            "schema": "hope.lab-market-data-import.v5",
            "database_name": actual_database_name,
            "dataset_version_id": str(dataset_version_id),
            "universe_version_id": str(universe_version_id),
            "manifest_sha256": result["manifest_hash"],
            "provider_payload_sha256": evidence.payload_sha256,
            "provider_contract_sha256": evidence.provider_contract_sha256,
            "storage_authorization_sha256": market_data_storage_authorization_sha256(
                storage_authorization
            ),
            "provider_rights_review_sha256": provider_rights_review_sha256(
                provider_rights_review
            ),
            "qualification_receipt_sha256": (
                market_data_export_qualification_sha256(qualification)
            ),
            "retain_until": storage_authorization.retain_until.isoformat(),
            "display_permitted": storage_authorization.display_permitted,
            "authorization_started_at": authorization_started_at.isoformat(),
            "authorization_committed_at": authorization_committed_at.isoformat(),
            "bar_count": result["bar_count"],
            "sealed": True,
            "paper_authority": False,
            "release_admission": False,
            "live_enabled": False,
        }
        receipt["import_binding_sha256"] = hashlib.sha256(
            _canonical_lab_import_binding(receipt)
        ).hexdigest()
        validate_bound_lab_import_receipt(
            receipt,
            expected_database_name=actual_database_name,
            expected_dataset_version_id=dataset_version_id,
            expected_universe_version_id=universe_version_id,
            evidence=evidence,
            storage_authorization=storage_authorization,
            qualification_receipt=qualification,
            persisted_manifest=result["manifest"],
        )
    return receipt
