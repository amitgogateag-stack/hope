from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Mapping, cast
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from hope.domain.market_data.context import PITMarketContext
from hope.domain.market_data.models import MarketBar
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    validate_provider_rights_storage_authorization,
)
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
)
from hope.infrastructure.repositories.market_data_manifest import (
    manifest_file_evidence,
    manifest_evidence,
    manifest_provider_rights_review,
    manifest_storage_authorization,
    manifest_universe_version_id,
    validate_manifest_storage_authorization,
    validate_manifest_membership,
)

_MARKET_EXCHANGES = {
    "INDIA": frozenset({"NSE", "BSE"}),
    "USA": frozenset({"NYSE", "NASDAQ", "AMEX", "ARCA"}),
}


def _verify_read_side_evidence(
    dataset: Mapping[str, object],
) -> set[tuple[UUID, datetime]]:
    manifest = dataset.get("manifest")
    if not isinstance(manifest, dict):
        raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_MANIFEST_BACKED_SEALED_VERSION")

    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    actual_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if dataset.get("manifest_hash") != actual_hash:
        raise ValueError("PIT_MARKET_CONTEXT_MANIFEST_CHECKSUM_MISMATCH")

    manifest_universe_id = manifest_universe_version_id(manifest)
    if dataset.get("universe_version_id") != manifest_universe_id:
        raise ValueError("PIT_MARKET_CONTEXT_MANIFEST_UNIVERSE_MISMATCH")
    if dataset.get("universe_pit_certified") is not True:
        raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_PIT_CERTIFIED_UNIVERSE")
    if dataset.get("actual_member_count") != dataset.get("declared_member_count"):
        raise ValueError("PIT_MARKET_CONTEXT_UNIVERSE_CARDINALITY_MISMATCH")

    source = dataset.get("source")
    if source is not None and type(source) is not str:
        raise ValueError("PIT_MARKET_CONTEXT_DATASET_SOURCE_INVALID")
    expected_keys, _ = manifest_evidence(
        manifest,
        expected_source=cast(str | None, source),
    )
    if not expected_keys:
        raise ValueError("PIT_MARKET_CONTEXT_MANIFEST_EVIDENCE_EMPTY")
    return expected_keys


def _verify_read_side_membership(
    expected_keys: set[tuple[UUID, datetime]],
    memberships: Mapping[UUID, tuple[datetime | None, datetime | None]],
) -> None:
    try:
        validate_manifest_membership(expected_keys, memberships=memberships)
    except ValueError as exc:
        raise ValueError("PIT_MARKET_CONTEXT_UNIVERSE_MEMBERSHIP_MISMATCH") from exc


def _verify_requested_universe(
    manifest_universe_version_id: UUID,
    requested_universe_version_id: UUID,
) -> None:
    if manifest_universe_version_id != requested_universe_version_id:
        raise ValueError("PIT_MARKET_CONTEXT_REQUESTED_UNIVERSE_MISMATCH")


def _verify_requested_instruments(
    expected_keys: set[tuple[UUID, datetime]],
    requested_instrument_ids: tuple[UUID, ...],
) -> None:
    if len(set(requested_instrument_ids)) != len(requested_instrument_ids):
        raise ValueError("PIT_MARKET_CONTEXT_DUPLICATE_REQUESTED_INSTRUMENT")
    declared_instrument_ids = {instrument_id for instrument_id, _ in expected_keys}
    if not set(requested_instrument_ids).issubset(declared_instrument_ids):
        raise ValueError("PIT_MARKET_CONTEXT_INSTRUMENT_OUTSIDE_MANIFEST")


def _verify_read_side_coverage(
    expected_keys: set[tuple[UUID, datetime]],
    persisted_keys: tuple[tuple[UUID, datetime], ...],
) -> None:
    persisted_key_set = {(instrument, event.astimezone(UTC)) for instrument, event in persisted_keys}
    if (
        len(persisted_key_set) != len(persisted_keys)
        or persisted_key_set != expected_keys
    ):
        raise ValueError("PIT_MARKET_CONTEXT_PERSISTED_COVERAGE_MISMATCH")


def _verify_read_side_storage_authorization(
    manifest: Mapping[str, object],
    storage_authorization: MarketDataStorageAuthorization | None,
    *,
    evaluated_at: datetime | None,
) -> ProviderRightsReview | None:
    """Re-authorize provider-bound bytes before any market-bar read.

    Historical synthetic manifests remain readable without a storage receipt.
    Provider provenance requires a sealed authorization and its exact runtime
    receipt, evaluated at a current instant. Denied grants and expired
    retention stop reads as well as ingestion.
    """
    declared = manifest_storage_authorization(manifest)
    if declared is None:
        if "provider_evidence" in manifest:
            raise ValueError("PIT_MARKET_CONTEXT_STORAGE_AUTHORIZATION_REQUIRED")
        if storage_authorization is not None or evaluated_at is not None:
            raise ValueError("PIT_MARKET_CONTEXT_STORAGE_AUTHORIZATION_MISMATCH")
        return None
    if storage_authorization is None or evaluated_at is None:
        raise ValueError("PIT_MARKET_CONTEXT_STORAGE_AUTHORIZATION_REQUIRED")
    try:
        validate_manifest_storage_authorization(manifest, storage_authorization)
    except ValueError as error:
        raise ValueError(
            "PIT_MARKET_CONTEXT_STORAGE_AUTHORIZATION_MISMATCH"
        ) from error
    rights_review = manifest_provider_rights_review(manifest)
    if rights_review is None:
        raise ValueError("PIT_MARKET_CONTEXT_PROVIDER_RIGHTS_REVIEW_REQUIRED")
    try:
        validate_provider_rights_storage_authorization(
            rights_review,
            storage_authorization,
        )
    except (TypeError, ValueError) as error:
        raise ValueError(
            "PIT_MARKET_CONTEXT_PROVIDER_RIGHTS_REVIEW_MISMATCH"
        ) from error
    evidence = manifest_file_evidence(manifest)
    if evidence is None:
        raise ValueError("PIT_MARKET_CONTEXT_PROVIDER_EVIDENCE_REQUIRED")
    storage_authorization.authorize(evidence, evaluated_at=evaluated_at)
    return rights_review


def _verify_read_side_provider_market(
    rights_review: ProviderRightsReview,
    expected_keys: set[tuple[UUID, datetime]],
    instrument_exchanges: Mapping[UUID, object],
) -> None:
    """Re-prove the complete manifest inventory belongs to its reviewed market."""
    expected_instrument_ids = {instrument_id for instrument_id, _ in expected_keys}
    if set(instrument_exchanges) != expected_instrument_ids or any(
        type(exchange) is not str
        or exchange not in _MARKET_EXCHANGES[rights_review.market]
        for exchange in instrument_exchanges.values()
    ):
        raise ValueError("PIT_MARKET_CONTEXT_PROVIDER_RIGHTS_MARKET_SCOPE_MISMATCH")


class PITMarketContextRepository:
    """Authoritative PIT context loader from verified manifest-backed evidence."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def manifest_hash(
        self,
        dataset_version_id: UUID,
        *,
        universe_version_id: UUID,
        required_interval_seconds: int | None = None,
    ) -> str:
        """Resolve and verify immutable sealed market-data identity without reading bars."""
        if not isinstance(dataset_version_id, UUID):
            raise TypeError("PIT_MARKET_CONTEXT_REPOSITORY_REQUIRES_DATASET_VERSION_ID")
        if not isinstance(universe_version_id, UUID):
            raise TypeError("PIT_MARKET_CONTEXT_REPOSITORY_REQUIRES_UNIVERSE_VERSION_ID")

        dataset = self._connection.execute(
            text(
                "SELECT dv.immutable, dv.vintage_label, d.pit_certified, d.source, "
                "m.manifest, m.manifest_hash, m.universe_version_id, "
                "uv.pit_certified AS universe_pit_certified, uv.declared_member_count, "
                "(SELECT count(*) FROM universe_members um "
                "WHERE um.universe_version_id = m.universe_version_id) AS actual_member_count "
                "FROM dataset_versions dv "
                "JOIN datasets d ON d.dataset_id = dv.dataset_id "
                "LEFT JOIN market_data_coverage_manifests m "
                "ON m.dataset_version_id = dv.dataset_version_id "
                "LEFT JOIN universe_versions uv "
                "ON uv.universe_version_id = m.universe_version_id "
                "WHERE dv.dataset_version_id = :dataset_version_id"
            ),
            {"dataset_version_id": dataset_version_id},
        ).mappings().first()
        if dataset is None:
            raise RuntimeError("PIT_MARKET_CONTEXT_DATASET_VERSION_NOT_FOUND")
        if not dataset["immutable"]:
            raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_IMMUTABLE_DATASET_VERSION")
        if not dataset["pit_certified"]:
            raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_PIT_CERTIFIED_DATASET")
        if dataset["vintage_label"] != "sealed" or dataset["manifest"] is None:
            raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_MANIFEST_BACKED_SEALED_VERSION")

        _verify_read_side_evidence(dict(dataset))
        _verify_requested_universe(dataset["universe_version_id"], universe_version_id)
        if required_interval_seconds is not None and any(
            window["interval_seconds"] != required_interval_seconds
            for window in dataset["manifest"]["windows"]
        ):
            raise ValueError("PIT_MARKET_CONTEXT_MANIFEST_CADENCE_MISMATCH")
        manifest_hash = dataset["manifest_hash"]
        if not isinstance(manifest_hash, str):
            raise ValueError("PIT_MARKET_CONTEXT_MANIFEST_CHECKSUM_MISMATCH")
        return manifest_hash

    def get(
        self,
        dataset_version_id: UUID,
        *,
        as_of: datetime,
        universe_version_id: UUID,
        instrument_ids: tuple[UUID, ...],
        storage_authorization: MarketDataStorageAuthorization | None = None,
    ) -> PITMarketContext:
        if not isinstance(dataset_version_id, UUID):
            raise TypeError("PIT_MARKET_CONTEXT_REPOSITORY_REQUIRES_DATASET_VERSION_ID")
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("PIT_MARKET_CONTEXT_REPOSITORY_REQUIRES_AWARE_AS_OF")
        if not isinstance(universe_version_id, UUID):
            raise TypeError("PIT_MARKET_CONTEXT_REPOSITORY_REQUIRES_UNIVERSE_VERSION_ID")
        if not isinstance(instrument_ids, tuple) or any(
            not isinstance(instrument_id, UUID) for instrument_id in instrument_ids
        ):
            raise TypeError("PIT_MARKET_CONTEXT_REPOSITORY_REQUIRES_INSTRUMENT_IDS")

        dataset = self._connection.execute(
            text(
                "SELECT dv.immutable, dv.vintage_label, d.pit_certified, d.source, "
                "m.manifest, m.manifest_hash, m.universe_version_id, "
                "uv.pit_certified AS universe_pit_certified, uv.declared_member_count, "
                "(SELECT count(*) FROM universe_members um "
                "WHERE um.universe_version_id = m.universe_version_id) AS actual_member_count "
                "FROM dataset_versions dv "
                "JOIN datasets d ON d.dataset_id = dv.dataset_id "
                "LEFT JOIN market_data_coverage_manifests m "
                "ON m.dataset_version_id = dv.dataset_version_id "
                "LEFT JOIN universe_versions uv "
                "ON uv.universe_version_id = m.universe_version_id "
                "WHERE dv.dataset_version_id = :dataset_version_id"
            ),
            {"dataset_version_id": dataset_version_id},
        ).mappings().first()
        if dataset is None:
            raise RuntimeError("PIT_MARKET_CONTEXT_DATASET_VERSION_NOT_FOUND")
        if not dataset["immutable"]:
            raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_IMMUTABLE_DATASET_VERSION")
        if not dataset["pit_certified"]:
            raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_PIT_CERTIFIED_DATASET")
        if dataset["vintage_label"] != "sealed" or dataset["manifest"] is None:
            raise ValueError("PIT_MARKET_CONTEXT_REQUIRES_MANIFEST_BACKED_SEALED_VERSION")

        expected_keys = _verify_read_side_evidence(dict(dataset))

        def verify_provider_read_authorization() -> None:
            evaluated_at: datetime | None = None
            if storage_authorization is not None:
                evaluated_at = self._connection.execute(
                    text("SELECT clock_timestamp()")
                ).scalar_one()
            rights_review = _verify_read_side_storage_authorization(
                dataset["manifest"], storage_authorization, evaluated_at=evaluated_at,
            )
            if rights_review is not None:
                instrument_rows = self._connection.execute(
                    text(
                        "SELECT instrument_id, exchange FROM instruments "
                        "WHERE instrument_id = ANY(:instrument_ids)"
                    ),
                    {
                        "instrument_ids": list(
                            {instrument_id for instrument_id, _ in expected_keys}
                        )
                    },
                ).all()
                _verify_read_side_provider_market(
                    rights_review,
                    expected_keys,
                    {row.instrument_id: row.exchange for row in instrument_rows},
                )

        verify_provider_read_authorization()
        _verify_requested_universe(dataset["universe_version_id"], universe_version_id)
        member_rows = self._connection.execute(
            text(
                "SELECT instrument_id, valid_from, valid_to FROM universe_members "
                "WHERE universe_version_id = :universe_version_id"
            ),
            {"universe_version_id": dataset["universe_version_id"]},
        ).mappings()
        _verify_read_side_membership(
            expected_keys,
            {
                row["instrument_id"]: (row["valid_from"], row["valid_to"])
                for row in member_rows
            },
        )
        _verify_requested_instruments(expected_keys, instrument_ids)
        if storage_authorization is not None:
            verify_provider_read_authorization()
        persisted_key_rows = self._connection.execute(
            text(
                "SELECT instrument_id, event_time FROM market_bars "
                "WHERE dataset_version_id = :dataset_version_id"
            ),
            {"dataset_version_id": dataset_version_id},
        ).all()
        _verify_read_side_coverage(
            expected_keys,
            tuple(
                (row.instrument_id, row.event_time)
                for row in persisted_key_rows
            ),
        )

        if not instrument_ids:
            return PITMarketContext(as_of=as_of, bars=())

        statement = text(
            "SELECT instrument_id, event_time, available_time, effective_time, ingestion_time, "
            "open, high, low, close, volume "
            "FROM hope_pit_market_bars(:dataset_version_id, :as_of) "
            "WHERE instrument_id IN :instrument_ids "
            "ORDER BY event_time, available_time, ingestion_time, instrument_id"
        ).bindparams(bindparam("instrument_ids", expanding=True))
        if storage_authorization is not None:
            verify_provider_read_authorization()
        rows = self._connection.execute(
            statement,
            {
                "dataset_version_id": dataset_version_id,
                "instrument_ids": instrument_ids,
                "as_of": as_of,
            },
        ).mappings()
        bars = tuple(
            MarketBar(
                instrument_id=str(row["instrument_id"]),
                event_time=row["event_time"],
                available_time=row["available_time"],
                effective_time=row["effective_time"],
                ingestion_time=row["ingestion_time"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
            )
            for row in rows
        )
        if storage_authorization is not None:
            verify_provider_read_authorization()
        return PITMarketContext(as_of=as_of, bars=bars)
