from __future__ import annotations

from datetime import UTC
from typing import Mapping, Protocol, runtime_checkable
from uuid import UUID

from hope.application.market_data.calendar import MarketSessionCalendar
from hope.infrastructure.market_data.file_provider import (
    MarketDataFileEvidence,
    VerifiedCsvMarketDataProvider,
)
from hope.infrastructure.market_data.identity import snapshot_request_bindings
from hope.infrastructure.market_data.ingestion import NormalizedMarketBarBatch
from hope.infrastructure.market_data.persistence import MarketBarSink
from hope.infrastructure.market_data.pipeline import ingest_market_data_window
from hope.infrastructure.market_data.provider import (
    MarketDataProvider,
    MarketDataRequest,
)
from hope.infrastructure.market_data.provider_rights import ProviderRightsReview
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
)


@runtime_checkable
class MarketDataVersionFinalizer(Protocol):
    def preflight(
        self,
        dataset_version_id: UUID,
        requests: tuple[MarketDataRequest, ...],
        *,
        identity_map: Mapping[tuple[str, str], UUID],
        provider_evidence: MarketDataFileEvidence | None = None,
        provider_rights_review: ProviderRightsReview | None = None,
        storage_authorization: MarketDataStorageAuthorization | None = None,
    ) -> None:
        ...

    def finalize(
        self,
        dataset_version_id: UUID,
        requests: tuple[MarketDataRequest, ...],
        *,
        identity_map: Mapping[tuple[str, str], UUID],
        provider_evidence: MarketDataFileEvidence | None = None,
        provider_rights_review: ProviderRightsReview | None = None,
        storage_authorization: MarketDataStorageAuthorization | None = None,
    ) -> None:
        ...


def ingest_and_seal_market_data_windows(
    provider: MarketDataProvider,
    sink: MarketBarSink,
    finalizer: MarketDataVersionFinalizer,
    dataset_version_id: UUID,
    requests: tuple[MarketDataRequest, ...],
    *,
    identity_map: Mapping[tuple[str, str], UUID],
    session_calendar: MarketSessionCalendar | None = None,
    provider_rights_review: ProviderRightsReview | None = None,
    storage_authorization: MarketDataStorageAuthorization | None = None,
) -> tuple[NormalizedMarketBarBatch, ...]:
    """Ingest deterministic windows only after durable-manifest preflight.

    Without a session calendar, windows must remain exactly contiguous. With a
    trusted calendar, closed-market gaps are allowed only when no expected slot
    exists between windows, and every requested event slot must be an in-session
    interval-grid timestamp. Before the first provider call, the finalizer proves
    that the runtime request plan exactly matches the persisted immutable coverage
    manifest. Finalization then revalidates persisted coverage under the database
    lock spanning verification through sealing.
    """

    if not isinstance(dataset_version_id, UUID):
        raise TypeError("MARKET_DATA_LIFECYCLE_REQUIRES_DATASET_VERSION_ID")
    if not isinstance(requests, tuple):
        raise TypeError("MARKET_DATA_LIFECYCLE_WINDOWS_REQUIRE_TUPLE")
    if not requests:
        raise ValueError("MARKET_DATA_LIFECYCLE_WINDOWS_REQUIRED")
    if type(provider) is VerifiedCsvMarketDataProvider:
        provider.validate_request_plan(requests)

    first = requests[0]
    for request in requests:
        if (
            request.source != first.source
            or request.source_symbols != first.source_symbols
            or request.interval != first.interval
        ):
            raise ValueError("MARKET_DATA_LIFECYCLE_WINDOWS_NOT_HOMOGENEOUS")
        if session_calendar is not None:
            requested_times = tuple(
                event_time
                for _, event_time in request.expected_keys[:: len(request.source_symbols)]
            )
            expected_times = session_calendar.expected_times(
                request.start,
                request.end,
                request.interval,
            )
            if requested_times != expected_times:
                raise ValueError("MARKET_DATA_LIFECYCLE_WINDOW_OUTSIDE_SESSION")

    for previous, current in zip(requests, requests[1:]):
        if current.start.astimezone(UTC) < previous.end.astimezone(UTC):
            raise ValueError("MARKET_DATA_LIFECYCLE_WINDOWS_OVERLAP_OR_OUT_OF_ORDER")
        if current.start.astimezone(UTC) == previous.end.astimezone(UTC):
            continue
        if session_calendar is None:
            raise ValueError("MARKET_DATA_LIFECYCLE_WINDOWS_NOT_CONTIGUOUS")
        if session_calendar.expected_times(
            previous.end,
            current.start,
            previous.interval,
        ):
            raise ValueError("MARKET_DATA_LIFECYCLE_WINDOWS_SKIP_TRADING_SLOTS")

    identity_map = snapshot_request_bindings(requests, identity_map)
    required_identity_keys = {
        (request.source, symbol)
        for request in requests
        for symbol in request.source_symbols
    }
    if any(key not in identity_map for key in required_identity_keys):
        raise ValueError("MARKET_DATA_LIFECYCLE_IDENTITY_MAP_INCOMPLETE")
    if any(not isinstance(identity_map[key], UUID) for key in required_identity_keys):
        raise TypeError("MARKET_DATA_LIFECYCLE_IDENTITY_MAP_INVALID")

    preflight = getattr(finalizer, "preflight", None)
    if not callable(preflight):
        raise TypeError("MARKET_DATA_LIFECYCLE_MANIFEST_PREFLIGHT_REQUIRED")
    provider_evidence = provider.evidence if type(provider) is VerifiedCsvMarketDataProvider else None
    if storage_authorization is not None and provider_evidence is None:
        raise ValueError("MARKET_DATA_STORAGE_AUTHORIZATION_REQUIRES_FILE_PROVIDER")
    if (storage_authorization is None) != (provider_rights_review is None):
        raise ValueError("PROVIDER_RIGHTS_REVIEW_AUTHORIZATION_REQUIRED")
    if provider_evidence is None:
        preflight(dataset_version_id, requests, identity_map=identity_map)
    elif storage_authorization is not None:
        preflight(
            dataset_version_id, requests, identity_map=identity_map,
            provider_evidence=provider_evidence,
            provider_rights_review=provider_rights_review,
            storage_authorization=storage_authorization,
        )
    else:
        preflight(
            dataset_version_id, requests, identity_map=identity_map,
            provider_evidence=provider_evidence,
        )

    batches = tuple(
        ingest_market_data_window(
            provider,
            sink,
            dataset_version_id,
            request,
            identity_map=identity_map,
        )
        for request in requests
    )
    if provider_evidence is None:
        finalizer.finalize(dataset_version_id, requests, identity_map=identity_map)
    elif storage_authorization is not None:
        finalizer.finalize(
            dataset_version_id, requests, identity_map=identity_map,
            provider_evidence=provider_evidence,
            provider_rights_review=provider_rights_review,
            storage_authorization=storage_authorization,
        )
    else:
        finalizer.finalize(
            dataset_version_id, requests, identity_map=identity_map,
            provider_evidence=provider_evidence,
        )
    return batches
