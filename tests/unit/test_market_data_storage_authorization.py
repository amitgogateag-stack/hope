from datetime import UTC, datetime, timedelta

import pytest

from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_payload,
    market_data_storage_authorization_sha256,
    parse_market_data_storage_authorization,
)

T0 = datetime(2026, 11, 29, 12, tzinfo=UTC)


def evidence(contract: str = "a" * 64) -> MarketDataFileEvidence:
    return MarketDataFileEvidence(
        source="SYNTHETIC_TEST_ONLY",
        payload_sha256="b" * 64,
        provider_contract_sha256=contract,
        observed_at=T0,
    )


def authorization(**changes) -> MarketDataStorageAuthorization:
    values = {
        "source": "SYNTHETIC_TEST_ONLY",
        "provider_contract_sha256": "a" * 64,
        "decision_receipt_sha256": "c" * 64,
        "permission_state": "GRANTED",
        "usage_scope": "RESEARCH_STORAGE",
        "valid_from": T0 - timedelta(days=1),
        "valid_until": T0 + timedelta(days=31),
        "retain_until": T0 + timedelta(days=30),
        "display_permitted": False,
    }
    values.update(changes)
    return MarketDataStorageAuthorization(**values)


def test_granted_exact_contract_is_digest_bound_and_keeps_display_separate():
    permit = authorization()
    permit.authorize(evidence(), evaluated_at=T0)

    payload = market_data_storage_authorization_payload(permit)
    assert payload["display_permitted"] is False
    assert payload["usage_scope"] == "RESEARCH_STORAGE"
    assert len(market_data_storage_authorization_sha256(permit)) == 64
    assert parse_market_data_storage_authorization(payload) == permit


@pytest.mark.parametrize("state", ["PENDING", "DENIED", "REVOKED"])
def test_non_granted_permission_fails_closed(state):
    with pytest.raises(ValueError, match="PERMISSION_NOT_GRANTED"):
        authorization(permission_state=state).authorize(evidence(), evaluated_at=T0)


def test_contract_mismatch_fails_closed():
    with pytest.raises(ValueError, match="CONTRACT_DIGEST_MISMATCH"):
        authorization().authorize(evidence("d" * 64), evaluated_at=T0)


def test_source_identity_is_bound_to_the_receipt():
    other_source = MarketDataFileEvidence(
        source="OTHER_SYNTHETIC_SOURCE",
        payload_sha256="b" * 64,
        provider_contract_sha256="a" * 64,
        observed_at=T0,
    )
    with pytest.raises(ValueError, match="SOURCE_MISMATCH"):
        authorization().authorize(other_source, evaluated_at=T0)


@pytest.mark.parametrize(
    ("observed_at", "evaluated_at", "message"),
    [
        (T0 - timedelta(days=2), T0, "EVIDENCE_OUTSIDE_GRANT"),
        (T0 + timedelta(seconds=1), T0, "EVIDENCE_FROM_FUTURE"),
    ],
)
def test_evidence_acquisition_time_must_be_covered_and_not_future(
    observed_at, evaluated_at, message
):
    observed = MarketDataFileEvidence(
        source="SYNTHETIC_TEST_ONLY",
        payload_sha256="b" * 64,
        provider_contract_sha256="a" * 64,
        observed_at=observed_at,
    )
    with pytest.raises(ValueError, match=message):
        authorization().authorize(observed, evaluated_at=evaluated_at)


@pytest.mark.parametrize(
    ("when", "message"),
    [
        (T0 - timedelta(days=2), "AUTHORIZATION_NOT_CURRENT"),
        (T0 + timedelta(days=31), "AUTHORIZATION_NOT_CURRENT"),
        (T0 + timedelta(days=30), "RETENTION_EXPIRED"),
    ],
)
def test_validity_and_retention_deadlines_fail_closed(when, message):
    with pytest.raises(ValueError, match=message):
        authorization().authorize(evidence(), evaluated_at=when)


def test_retention_must_be_bounded_by_permission_window():
    with pytest.raises(ValueError, match="RETENTION_WINDOW_INVALID"):
        authorization(retain_until=T0 + timedelta(days=32))


def test_scope_and_display_boolean_are_strict():
    with pytest.raises(ValueError, match="SOURCE_INVALID"):
        authorization(source=" SYNTHETIC_TEST_ONLY")
    with pytest.raises(ValueError, match="USAGE_SCOPE_INVALID"):
        authorization(usage_scope="DISPLAY")
    with pytest.raises(TypeError, match="DISPLAY_PERMISSION_INVALID"):
        authorization(display_permitted=0)


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "hope.market-data-storage-authorization.v0"},
        {"schema": "hope.market-data-storage-authorization.v1"},
        {"valid_from": "2026-11-28T12:00:00Z"},
        {"unexpected": "field"},
    ],
)
def test_parser_rejects_unknown_or_noncanonical_receipts(change):
    payload = {**market_data_storage_authorization_payload(authorization()), **change}
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_INVALID"):
        parse_market_data_storage_authorization(payload)
