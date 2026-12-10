from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hope.infrastructure.market_data.file_provider import (
    MarketDataFileEvidence,
    VerifiedCsvMarketDataProvider,
    market_data_file_evidence_payload,
    market_data_file_evidence_sha256,
)
from hope.infrastructure.market_data.lifecycle import (
    ingest_and_seal_market_data_windows,
)
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_payload,
)
from hope.infrastructure.market_data.recovery import ingest_market_data_recovery_windows
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_payload,
)
from hope.infrastructure.repositories.market_data_manifest import (
    build_market_data_manifest,
    manifest_evidence,
    manifest_file_evidence,
    manifest_provider_rights_review,
    manifest_storage_authorization,
    validate_manifest_file_evidence,
    validate_manifest_provider_rights_review,
    validate_manifest_storage_authorization,
)

HEADER = "source,source_symbol,event_time,available_time,ingestion_time,effective_time,open,high,low,close,volume\n"
ROW = "TEST,ABC,2026-11-20T14:30:00Z,2026-11-20T14:31:00Z,2026-11-20T14:32:00Z,,100,101,99,100,10\n"


def evidence(payload: bytes = (HEADER + ROW).encode(), **changes) -> MarketDataFileEvidence:
    values = dict(
        source="TEST",
        payload_sha256=hashlib.sha256(payload).hexdigest(),
        provider_contract_sha256="c" * 64,
        observed_at=datetime(2026, 11, 20, 14, 35, tzinfo=UTC),
    )
    values.update(changes)
    return MarketDataFileEvidence(**values)


def rights_review(
    pinned: MarketDataFileEvidence,
    *,
    display: bool = False,
) -> ProviderRightsReview:
    return ProviderRightsReview(
        source=pinned.source,
        market="USA",
        provider_account_sha256="8" * 64,
        provider_contract_sha256=pinned.provider_contract_sha256,
        decision_receipt_sha256="d" * 64,
        rights=(
            ("MARKET_DATA_ACCESS", "GRANTED"),
            ("RESEARCH_STORAGE", "GRANTED"),
            ("PRIVATE_DASHBOARD_DISPLAY", "GRANTED" if display else "PENDING"),
            ("DERIVED_ANALYTICS", "PENDING"),
            ("BACKTESTING", "PENDING"),
            ("PAPER_SIMULATION", "PENDING"),
            ("BACKUP_RETENTION", "PENDING"),
            ("EXCHANGE_LICENSING", "GRANTED"),
        ),
        valid_from=datetime(2026, 11, 20, tzinfo=UTC),
        valid_until=datetime(2026, 12, 20, tzinfo=UTC),
        retain_until=datetime(2026, 12, 19, tzinfo=UTC),
    )


def request() -> MarketDataRequest:
    start = datetime(2026, 11, 20, 14, 30, tzinfo=UTC)
    return MarketDataRequest(
        source="TEST", source_symbols=("ABC",), start=start,
        end=start + timedelta(minutes=1), interval=timedelta(minutes=1),
    )


def test_manifest_canonically_binds_file_and_provider_contract_identity():
    instrument = uuid4()
    pinned = evidence(max_bytes=7)
    manifest = build_market_data_manifest(
        uuid4(), (request(),), identity_map={("TEST", "ABC"): instrument},
        provider_evidence=pinned,
    )
    assert manifest["provider_evidence"] == market_data_file_evidence_payload(pinned)
    restored = manifest_file_evidence(manifest)
    assert restored is not None
    assert market_data_file_evidence_payload(restored) == market_data_file_evidence_payload(pinned)
    assert restored.max_bytes == 32 * 1024 * 1024  # runtime read bound is not provenance
    assert manifest_evidence(manifest)[0] == {(instrument, request().start)}
    validate_manifest_file_evidence(manifest, pinned)


def test_file_evidence_digest_is_canonical_and_excludes_runtime_read_bound():
    first = evidence(max_bytes=7)
    second = evidence(max_bytes=31)
    canonical = json.dumps(
        market_data_file_evidence_payload(first),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    assert market_data_file_evidence_sha256(first) == hashlib.sha256(
        canonical
    ).hexdigest()
    assert market_data_file_evidence_sha256(second) == (
        market_data_file_evidence_sha256(first)
    )


def test_manifest_canonically_binds_storage_permission_and_retention():
    pinned = evidence()
    review = rights_review(pinned)
    authorization = review.storage_authorization()
    manifest = build_market_data_manifest(
        uuid4(),
        (request(),),
        identity_map={("TEST", "ABC"): uuid4()},
        provider_evidence=pinned,
        provider_rights_review=review,
        storage_authorization=authorization,
    )
    assert manifest["provider_rights_review"] == provider_rights_review_payload(review)
    assert manifest["storage_authorization"] == (
        market_data_storage_authorization_payload(authorization)
    )
    assert manifest_storage_authorization(manifest) == authorization
    assert manifest_provider_rights_review(manifest) == review
    validate_manifest_provider_rights_review(manifest, review)
    validate_manifest_storage_authorization(manifest, authorization)


def test_storage_authorization_requires_matching_provider_evidence():
    mismatched_evidence = evidence(provider_contract_sha256="d" * 64)
    review = rights_review(mismatched_evidence)
    authorization = review.storage_authorization()
    with pytest.raises(ValueError, match="CONTRACT_DIGEST_MISMATCH"):
        build_market_data_manifest(
            uuid4(),
            (request(),),
            identity_map={("TEST", "ABC"): uuid4()},
            provider_evidence=evidence(),
            provider_rights_review=review,
            storage_authorization=authorization,
        )


def test_runtime_storage_authorization_must_match_manifest():
    pinned = evidence()
    review = rights_review(pinned)
    authorization = review.storage_authorization()
    manifest = build_market_data_manifest(
        uuid4(), (request(),), identity_map={("TEST", "ABC"): uuid4()},
        provider_evidence=pinned, provider_rights_review=review,
        storage_authorization=authorization,
    )
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_MISMATCH"):
        validate_manifest_storage_authorization(manifest, None)
    replacement = MarketDataStorageAuthorization(
        source=authorization.source,
        provider_contract_sha256=authorization.provider_contract_sha256,
        decision_receipt_sha256="e" * 64,
        permission_state=authorization.permission_state,
        usage_scope=authorization.usage_scope,
        valid_from=authorization.valid_from,
        valid_until=authorization.valid_until,
        retain_until=authorization.retain_until,
        display_permitted=authorization.display_permitted,
    )
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_MISMATCH"):
        validate_manifest_storage_authorization(manifest, replacement)


def test_manifest_rejects_provider_evidence_from_another_source():
    with pytest.raises(ValueError, match="PROVIDER_EVIDENCE_SOURCE_MISMATCH"):
        build_market_data_manifest(
            uuid4(), (request(),), identity_map={("TEST", "ABC"): uuid4()},
            provider_evidence=evidence(source="OTHER"),
        )


def test_manifest_rejects_export_observed_before_declared_window_closed():
    with pytest.raises(ValueError, match="PROVIDER_EVIDENCE_PRECEDES_WINDOW"):
        build_market_data_manifest(
            uuid4(), (request(),), identity_map={("TEST", "ABC"): uuid4()},
            provider_evidence=evidence(
                observed_at=datetime(2026, 11, 20, 14, 30, tzinfo=UTC)
            ),
        )


def test_manifest_parser_rejects_window_closing_after_provider_observation():
    manifest = build_market_data_manifest(
        uuid4(),
        (request(),),
        identity_map={("TEST", "ABC"): uuid4()},
        provider_evidence=evidence(),
    )
    windows = manifest["windows"]
    assert isinstance(windows, list)
    window = windows[0]
    assert isinstance(window, dict)
    window["end"] = datetime(2026, 11, 20, 14, 36, tzinfo=UTC).isoformat()

    with pytest.raises(ValueError, match="PROVIDER_EVIDENCE_PRECEDES_WINDOW"):
        manifest_evidence(manifest)


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "hope.market-data-file-evidence.v0"},
        {"payload_sha256": "A" * 64},
        {"observed_at": "2026-11-20T14:35:00Z"},
        {"extra": "field"},
    ],
)
def test_manifest_parser_rejects_noncanonical_or_unknown_evidence(change):
    manifest = build_market_data_manifest(
        uuid4(), (request(),), identity_map={("TEST", "ABC"): uuid4()},
        provider_evidence=evidence(),
    )
    manifest["provider_evidence"] = {**manifest["provider_evidence"], **change}
    with pytest.raises(ValueError, match="FILE_PROVIDER_MANIFEST_EVIDENCE_INVALID"):
        manifest_evidence(manifest)


def test_runtime_evidence_must_exactly_match_immutable_manifest():
    manifest = build_market_data_manifest(
        uuid4(), (request(),), identity_map={("TEST", "ABC"): uuid4()},
        provider_evidence=evidence(),
    )
    with pytest.raises(ValueError, match="PROVIDER_EVIDENCE_MISMATCH"):
        validate_manifest_file_evidence(manifest, None)
    with pytest.raises(ValueError, match="PROVIDER_EVIDENCE_MISMATCH"):
        validate_manifest_file_evidence(manifest, evidence(provider_contract_sha256="d" * 64))


def test_file_provider_evidence_crosses_preflight_and_final_seal(tmp_path):
    payload = (HEADER + ROW).encode()
    path = tmp_path / "export.csv"
    path.write_bytes(payload)
    pinned = evidence(payload)
    provider = VerifiedCsvMarketDataProvider(path, pinned)
    review = rights_review(pinned)
    authorization = review.storage_authorization()
    version, instrument = uuid4(), uuid4()
    calls = []

    class Sink:
        def append(self, dataset_version_id, bars):
            calls.append(("append", dataset_version_id, bars))

    class Finalizer:
        def preflight(self, dataset_version_id, requests, *, identity_map,
                      provider_evidence, provider_rights_review,
                      storage_authorization):
            calls.append(("preflight", provider_evidence,
                          provider_rights_review, storage_authorization))

        def finalize(self, dataset_version_id, requests, *, identity_map,
                     provider_evidence, provider_rights_review,
                     storage_authorization):
            calls.append(("finalize", provider_evidence,
                          provider_rights_review, storage_authorization))

    result = ingest_and_seal_market_data_windows(
        provider, Sink(), Finalizer(), version, (request(),),
        identity_map={("TEST", "ABC"): instrument},
        provider_rights_review=review,
        storage_authorization=authorization,
    )
    assert result[0].safe_to_persist
    assert calls[0] == ("preflight", pinned, review, authorization)
    assert calls[1][0:2] == ("append", version)
    assert calls[2] == ("finalize", pinned, review, authorization)


def test_file_provider_recovery_requires_same_evidence_before_read(tmp_path):
    payload = (HEADER + ROW).encode()
    path = tmp_path / "export.csv"
    path.write_bytes(payload)
    pinned = evidence(payload)
    provider = VerifiedCsvMarketDataProvider(path, pinned)
    calls = []

    class Authorizer:
        def preflight_subset(self, dataset_version_id, requests, *, identity_map, provider_evidence):
            calls.append(provider_evidence)

    class Sink:
        def append(self, dataset_version_id, bars):
            calls.append(bars)

    result = ingest_market_data_recovery_windows(
        provider, Sink(), Authorizer(), uuid4(), (request(),),
        identity_map={("TEST", "ABC"): uuid4()},
    )
    assert result[0].safe_to_persist
    assert calls[0] == pinned
    assert len(calls[1]) == 1
