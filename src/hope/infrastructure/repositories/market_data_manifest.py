from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Mapping, cast
from uuid import UUID

from sqlalchemy import Connection, text

from hope.infrastructure.market_data.file_provider import (
    MarketDataFileEvidence,
    market_data_file_evidence_payload,
    parse_market_data_file_evidence,
)
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    parse_provider_rights_review,
    provider_rights_review_payload,
    validate_provider_rights_storage_authorization,
)
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_payload,
    parse_market_data_storage_authorization,
)


class SqlAlchemyMarketDataCoverageManifestRepository:
    """Declare one immutable intended-coverage manifest per empty staging version."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def declare(
        self,
        dataset_version_id: UUID,
        universe_version_id: UUID,
        requests: tuple[MarketDataRequest, ...],
        *,
        identity_map: Mapping[tuple[str, str], UUID],
        provider_evidence: MarketDataFileEvidence | None = None,
        provider_rights_review: ProviderRightsReview | None = None,
        storage_authorization: MarketDataStorageAuthorization | None = None,
    ) -> None:
        if not isinstance(dataset_version_id, UUID):
            raise TypeError("MARKET_DATA_MANIFEST_REQUIRES_DATASET_VERSION_ID")
        if not isinstance(universe_version_id, UUID):
            raise TypeError("MARKET_DATA_MANIFEST_REQUIRES_UNIVERSE_VERSION_ID")

        payload = build_market_data_manifest(
            universe_version_id,
            requests,
            identity_map=identity_map,
            provider_evidence=provider_evidence,
            provider_rights_review=provider_rights_review,
            storage_authorization=storage_authorization,
        )
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        manifest_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        with self._connection.begin_nested():
            version = self._connection.execute(
                text(
                    "SELECT dv.immutable, dv.vintage_label, d.source "
                    "FROM dataset_versions dv "
                    "JOIN datasets d ON d.dataset_id = dv.dataset_id "
                    "WHERE dv.dataset_version_id = :version_id FOR UPDATE"
                ),
                {"version_id": dataset_version_id},
            ).mappings().one_or_none()
            if version is None:
                raise ValueError("MARKET_DATA_MANIFEST_DATASET_VERSION_NOT_FOUND")
            if version["immutable"]:
                raise ValueError("MARKET_DATA_MANIFEST_DATASET_VERSION_IMMUTABLE")
            if version["vintage_label"] != "staging":
                raise ValueError("MARKET_DATA_MANIFEST_REQUIRES_STAGING_VERSION")
            if any(request.source != version["source"] for request in requests):
                raise ValueError("MARKET_DATA_MANIFEST_DATASET_SOURCE_MISMATCH")

            universe = self._connection.execute(
                text(
                    "SELECT pit_certified, declared_member_count FROM universe_versions "
                    "WHERE universe_version_id = :universe_version_id FOR SHARE"
                ),
                {"universe_version_id": universe_version_id},
            ).mappings().one_or_none()
            if universe is None:
                raise ValueError("MARKET_DATA_MANIFEST_UNIVERSE_VERSION_NOT_FOUND")
            if not universe["pit_certified"]:
                raise ValueError("MARKET_DATA_MANIFEST_UNIVERSE_NOT_PIT_CERTIFIED")

            member_rows = self._connection.execute(
                text(
                    "SELECT instrument_id, valid_from, valid_to FROM universe_members "
                    "WHERE universe_version_id = :universe_version_id"
                ),
                {"universe_version_id": universe_version_id},
            ).mappings().all()
            if len(member_rows) != universe["declared_member_count"]:
                raise ValueError("MARKET_DATA_MANIFEST_UNIVERSE_CARDINALITY_MISMATCH")

            memberships = {
                row["instrument_id"]: (row["valid_from"], row["valid_to"])
                for row in member_rows
            }
            _validate_requested_membership(
                requests,
                identity_map=identity_map,
                memberships=memberships,
            )

            existing = self._connection.execute(
                text(
                    "SELECT manifest_hash, universe_version_id "
                    "FROM market_data_coverage_manifests "
                    "WHERE dataset_version_id = :version_id"
                ),
                {"version_id": dataset_version_id},
            ).mappings().one_or_none()
            if existing is not None:
                if (
                    existing["manifest_hash"] != manifest_hash
                    or existing["universe_version_id"] != universe_version_id
                ):
                    raise ValueError("MARKET_DATA_MANIFEST_CONFLICT")
                return

            bar_count: int = self._connection.execute(
                text(
                    "SELECT count(*) FROM market_bars "
                    "WHERE dataset_version_id = :version_id"
                ),
                {"version_id": dataset_version_id},
            ).scalar_one()
            if bar_count:
                raise ValueError("MARKET_DATA_MANIFEST_REQUIRES_EMPTY_STAGING_VERSION")

            self._connection.execute(
                text(
                    "INSERT INTO market_data_coverage_manifests("
                    "dataset_version_id, universe_version_id, manifest_hash, manifest"
                    ") VALUES ("
                    ":version_id, :universe_version_id, :manifest_hash, CAST(:manifest AS JSONB)"
                    ")"
                ),
                {
                    "version_id": dataset_version_id,
                    "universe_version_id": universe_version_id,
                    "manifest_hash": manifest_hash,
                    "manifest": canonical,
                },
            )


def build_market_data_manifest(
    universe_version_id: UUID,
    requests: tuple[MarketDataRequest, ...],
    *,
    identity_map: Mapping[tuple[str, str], UUID],
    provider_evidence: MarketDataFileEvidence | None = None,
    provider_rights_review: ProviderRightsReview | None = None,
    storage_authorization: MarketDataStorageAuthorization | None = None,
) -> dict[str, object]:
    if not isinstance(universe_version_id, UUID):
        raise TypeError("MARKET_DATA_MANIFEST_REQUIRES_UNIVERSE_VERSION_ID")
    if not requests:
        raise ValueError("MARKET_DATA_MANIFEST_WINDOWS_REQUIRED")

    windows: list[dict[str, object]] = []
    declared_keys: set[tuple[UUID, datetime]] = set()
    for request in requests:
        interval_seconds = request.interval.total_seconds()
        if not interval_seconds.is_integer():
            raise ValueError("MARKET_DATA_MANIFEST_INTERVAL_REQUIRES_WHOLE_SECONDS")

        instruments: list[dict[str, str]] = []
        for symbol in request.source_symbols:
            key = (request.source, symbol)
            if key not in identity_map:
                raise ValueError("MARKET_DATA_MANIFEST_IDENTITY_MAP_INCOMPLETE")
            instrument_id = identity_map[key]
            if not isinstance(instrument_id, UUID):
                raise TypeError("MARKET_DATA_MANIFEST_IDENTITY_MAP_INVALID")
            instruments.append(
                {
                    "source_symbol": symbol,
                    "instrument_id": str(instrument_id),
                }
            )
        request_keys = tuple(
            (identity_map[(request.source, source_symbol)], event_time)
            for source_symbol, event_time in request.expected_keys
        )
        if (
            len(set(request_keys)) != len(request_keys)
            or declared_keys.intersection(request_keys)
        ):
            raise ValueError("MARKET_DATA_MANIFEST_DUPLICATE_LOGICAL_KEY")
        declared_keys.update(request_keys)
        windows.append(
            {
                "source": request.source,
                "start": request.start.isoformat(),
                "end": request.end.isoformat(),
                "interval_seconds": int(interval_seconds),
                "instruments": instruments,
            }
        )
    payload: dict[str, object] = {
        "version": 2,
        "universe_version_id": str(universe_version_id),
        "windows": windows,
    }
    if provider_evidence is not None:
        evidence_payload = market_data_file_evidence_payload(provider_evidence)
        if any(request.source != provider_evidence.source for request in requests):
            raise ValueError("MARKET_DATA_MANIFEST_PROVIDER_EVIDENCE_SOURCE_MISMATCH")
        if provider_evidence.observed_at < max(request.end.astimezone(UTC) for request in requests):
            raise ValueError("MARKET_DATA_MANIFEST_PROVIDER_EVIDENCE_PRECEDES_WINDOW")
        payload["provider_evidence"] = evidence_payload
    if storage_authorization is not None:
        if provider_evidence is None:
            raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_REQUIRES_EVIDENCE")
        if provider_rights_review is None:
            raise ValueError("PROVIDER_RIGHTS_REVIEW_REQUIRED")
        if storage_authorization.source != provider_evidence.source:
            raise ValueError("MARKET_DATA_STORAGE_SOURCE_MISMATCH")
        if (
            storage_authorization.provider_contract_sha256
            != provider_evidence.provider_contract_sha256
        ):
            raise ValueError("MARKET_DATA_STORAGE_CONTRACT_DIGEST_MISMATCH")
        validate_provider_rights_storage_authorization(
            provider_rights_review,
            storage_authorization,
        )
        payload["provider_rights_review"] = provider_rights_review_payload(
            provider_rights_review
        )
        payload["storage_authorization"] = market_data_storage_authorization_payload(
            storage_authorization
        )
    elif provider_rights_review is not None:
        raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_REQUIRED")
    return payload


def manifest_file_evidence(manifest: Mapping[str, object]) -> MarketDataFileEvidence | None:
    if "provider_evidence" not in manifest:
        return None
    return parse_market_data_file_evidence(manifest["provider_evidence"])


def manifest_storage_authorization(
    manifest: Mapping[str, object],
) -> MarketDataStorageAuthorization | None:
    if "storage_authorization" not in manifest:
        return None
    return parse_market_data_storage_authorization(manifest["storage_authorization"])


def manifest_provider_rights_review(
    manifest: Mapping[str, object],
) -> ProviderRightsReview | None:
    if "provider_rights_review" not in manifest:
        return None
    return parse_provider_rights_review(manifest["provider_rights_review"])


def validate_manifest_provider_rights_review(
    manifest: Mapping[str, object],
    provider_rights_review: ProviderRightsReview | None,
) -> None:
    declared = manifest_provider_rights_review(manifest)
    if declared is None and provider_rights_review is None:
        return
    if declared is None or provider_rights_review is None:
        raise ValueError("PROVIDER_RIGHTS_REVIEW_MISMATCH")
    if provider_rights_review_payload(declared) != provider_rights_review_payload(
        provider_rights_review
    ):
        raise ValueError("PROVIDER_RIGHTS_REVIEW_MISMATCH")


def validate_manifest_storage_authorization(
    manifest: Mapping[str, object],
    storage_authorization: MarketDataStorageAuthorization | None,
) -> None:
    declared = manifest_storage_authorization(manifest)
    if declared is None and storage_authorization is None:
        return
    if declared is None or storage_authorization is None:
        raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_MISMATCH")
    if market_data_storage_authorization_payload(declared) != (
        market_data_storage_authorization_payload(storage_authorization)
    ):
        raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_MISMATCH")


def validate_manifest_file_evidence(
    manifest: Mapping[str, object],
    provider_evidence: MarketDataFileEvidence | None,
) -> None:
    declared = manifest_file_evidence(manifest)
    if declared is None and provider_evidence is None:
        return
    if declared is None or provider_evidence is None:
        raise ValueError("MARKET_DATA_PROVIDER_EVIDENCE_MISMATCH")
    if market_data_file_evidence_payload(declared) != market_data_file_evidence_payload(provider_evidence):
        raise ValueError("MARKET_DATA_PROVIDER_EVIDENCE_MISMATCH")


def manifest_universe_version_id(manifest: Mapping[str, object]) -> UUID:
    if manifest.get("version") != 2:
        raise ValueError("MARKET_DATA_MANIFEST_VERSION_UNSUPPORTED")
    try:
        universe_version_id_text = manifest["universe_version_id"]
    except KeyError as exc:
        raise ValueError("MARKET_DATA_MANIFEST_INVALID") from exc
    if not isinstance(universe_version_id_text, str):
        raise ValueError("MARKET_DATA_MANIFEST_INVALID")
    try:
        universe_version_id = UUID(universe_version_id_text)
    except ValueError as exc:
        raise ValueError("MARKET_DATA_MANIFEST_INVALID") from exc
    if str(universe_version_id) != universe_version_id_text:
        raise ValueError("MARKET_DATA_MANIFEST_INVALID")
    return universe_version_id


def manifest_expected_keys(manifest: Mapping[str, object]) -> set[tuple[UUID, datetime]]:
    return manifest_evidence(manifest)[0]


def manifest_evidence(
    manifest: Mapping[str, object],
    *,
    expected_source: str | None = None,
) -> tuple[set[tuple[UUID, datetime]], dict[tuple[str, str], UUID]]:
    manifest_universe_version_id(manifest)
    provider_evidence = manifest_file_evidence(manifest)
    raw_windows = manifest.get("windows")
    if not isinstance(raw_windows, list) or not raw_windows:
        raise ValueError("MARKET_DATA_MANIFEST_INVALID")

    expected: set[tuple[UUID, datetime]] = set()
    identity_bindings: dict[tuple[str, str], UUID] = {}
    for raw_window in raw_windows:
        if not isinstance(raw_window, dict):
            raise ValueError("MARKET_DATA_MANIFEST_INVALID")
        try:
            source = raw_window["source"]
            start_text = raw_window["start"]
            end_text = raw_window["end"]
            interval_seconds = raw_window["interval_seconds"]
            instruments = raw_window["instruments"]
        except KeyError as exc:
            raise ValueError("MARKET_DATA_MANIFEST_INVALID") from exc
        if (
            not isinstance(start_text, str)
            or not isinstance(end_text, str)
            or not isinstance(interval_seconds, int)
            or isinstance(interval_seconds, bool)
        ):
            raise ValueError("MARKET_DATA_MANIFEST_INVALID")
        try:
            start = datetime.fromisoformat(start_text)
            end = datetime.fromisoformat(end_text)
            interval = timedelta(seconds=interval_seconds)
        except (ValueError, OverflowError) as exc:
            raise ValueError("MARKET_DATA_MANIFEST_INVALID") from exc
        if (
            not isinstance(source, str)
            or not source
            or source != source.strip()
            or start.isoformat() != start_text
            or end.isoformat() != end_text
            or start.tzinfo is None
            or start.utcoffset() is None
            or end.tzinfo is None
            or end.utcoffset() is None
            or end <= start
            or interval <= timedelta(0)
            or (end - start) % interval != timedelta(0)
        ):
            raise ValueError("MARKET_DATA_MANIFEST_INVALID")
        if expected_source is not None and source != expected_source:
            raise ValueError("MARKET_DATA_MANIFEST_DATASET_SOURCE_MISMATCH")
        if provider_evidence is not None and source != provider_evidence.source:
            raise ValueError("MARKET_DATA_MANIFEST_PROVIDER_EVIDENCE_SOURCE_MISMATCH")
        if not isinstance(instruments, list) or not instruments:
            raise ValueError("MARKET_DATA_MANIFEST_INVALID")

        instrument_ids: list[UUID] = []
        source_symbols: list[str] = []
        for instrument in instruments:
            if not isinstance(instrument, dict):
                raise ValueError("MARKET_DATA_MANIFEST_INVALID")
            try:
                source_symbol = instrument["source_symbol"]
                instrument_id_text = instrument["instrument_id"]
                instrument_id = UUID(str(instrument_id_text))
            except (KeyError, ValueError) as exc:
                raise ValueError("MARKET_DATA_MANIFEST_INVALID") from exc
            if (
                not isinstance(source_symbol, str)
                or not source_symbol
                or source_symbol != source_symbol.strip()
                or not isinstance(instrument_id_text, str)
                or str(instrument_id) != instrument_id_text
            ):
                raise ValueError("MARKET_DATA_MANIFEST_INVALID")
            identity_key = (source, source_symbol)
            existing_instrument_id = identity_bindings.get(identity_key)
            if (
                existing_instrument_id is not None
                and existing_instrument_id != instrument_id
            ):
                raise ValueError("MARKET_DATA_MANIFEST_IDENTITY_BINDING_CONFLICT")
            identity_bindings[identity_key] = instrument_id
            source_symbols.append(source_symbol)
            instrument_ids.append(instrument_id)
        if (
            len(set(source_symbols)) != len(source_symbols)
            or len(set(instrument_ids)) != len(instrument_ids)
        ):
            raise ValueError("MARKET_DATA_MANIFEST_INVALID")

        # Interpret immutable window strings as instants without rewriting their
        # original offsets or changing the manifest's content hash.
        cursor = start.astimezone(UTC)
        end_utc = end.astimezone(UTC)
        if provider_evidence is not None and provider_evidence.observed_at < end_utc:
            raise ValueError("MARKET_DATA_MANIFEST_PROVIDER_EVIDENCE_PRECEDES_WINDOW")
        while cursor < end_utc:
            window_keys = {(instrument_id, cursor) for instrument_id in instrument_ids}
            if expected.intersection(window_keys):
                raise ValueError("MARKET_DATA_MANIFEST_DUPLICATE_LOGICAL_KEY")
            expected.update(window_keys)
            cursor += interval
    return expected, identity_bindings


def manifest_expected_keys_for_requests(
    manifest: Mapping[str, object],
    requests: tuple[MarketDataRequest, ...],
    *,
    identity_map: Mapping[tuple[str, str], UUID],
    expected_source: str | None = None,
) -> set[tuple[UUID, datetime]]:
    expected, declared_identity_bindings = manifest_evidence(
        manifest,
        expected_source=expected_source,
    )
    for request in requests:
        for source_symbol in request.source_symbols:
            identity_key = (request.source, source_symbol)
            if identity_key not in identity_map:
                raise ValueError("MARKET_DATA_FINALIZE_IDENTITY_MAP_INCOMPLETE")
            instrument_id = identity_map[identity_key]
            if declared_identity_bindings.get(identity_key) != instrument_id:
                raise ValueError("MARKET_DATA_REQUEST_IDENTITY_BINDING_MISMATCH")
    return expected


def validate_manifest_request_subset(
    manifest: Mapping[str, object],
    requests: tuple[MarketDataRequest, ...],
    *,
    identity_map: Mapping[tuple[str, str], UUID],
) -> None:
    """Require each recovery key to retain its declared window contract."""
    manifest_evidence(manifest)
    raw_windows = cast(list[dict[str, object]], manifest["windows"])
    for request in requests:
        request_interval_seconds = request.interval.total_seconds()
        for source_symbol, event_time in request.expected_keys:
            identity_key = (request.source, source_symbol)
            instrument_id = identity_map.get(identity_key)
            if not isinstance(instrument_id, UUID):
                raise ValueError("MARKET_DATA_RECOVERY_REQUEST_CONTRACT_MISMATCH")

            authorized = any(
                raw_window["source"] == request.source
                and raw_window["interval_seconds"] == request_interval_seconds
                and datetime.fromisoformat(cast(str, raw_window["start"]))
                <= event_time
                < datetime.fromisoformat(cast(str, raw_window["end"]))
                and {
                    "source_symbol": source_symbol,
                    "instrument_id": str(instrument_id),
                }
                in cast(list[dict[str, str]], raw_window["instruments"])
                for raw_window in raw_windows
            )
            if not authorized:
                raise ValueError("MARKET_DATA_RECOVERY_REQUEST_CONTRACT_MISMATCH")


def validate_manifest_membership(
    expected_keys: set[tuple[UUID, datetime]],
    *,
    memberships: Mapping[UUID, tuple[datetime | None, datetime | None]],
) -> None:
    """Prove every declared bar belongs to the bound PIT universe interval."""
    for instrument_id, event_time in expected_keys:
        interval = memberships.get(instrument_id)
        if interval is None:
            raise ValueError("MARKET_DATA_MANIFEST_INSTRUMENT_NOT_IN_UNIVERSE")
        valid_from, valid_to = interval
        if valid_from is not None and event_time < valid_from:
            raise ValueError("MARKET_DATA_MANIFEST_REQUEST_OUTSIDE_UNIVERSE_MEMBERSHIP")
        if valid_to is not None and event_time >= valid_to:
            raise ValueError("MARKET_DATA_MANIFEST_REQUEST_OUTSIDE_UNIVERSE_MEMBERSHIP")


def _validate_requested_membership(
    requests: tuple[MarketDataRequest, ...],
    *,
    identity_map: Mapping[tuple[str, str], UUID],
    memberships: Mapping[UUID, tuple[datetime | None, datetime | None]],
) -> None:
    expected_keys = {
        (identity_map[(request.source, source_symbol)], event_time)
        for request in requests
        for source_symbol, event_time in request.expected_keys
    }
    validate_manifest_membership(expected_keys, memberships=memberships)
