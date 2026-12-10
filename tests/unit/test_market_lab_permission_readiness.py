from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest

from hope.application.market_data.lab_compatibility import (
    _evaluate_provider_permission,
    _provider_permission_binding,
    inspect_market_lab_compatibility,
)
from hope.infrastructure.market_data.file_provider import (
    MarketDataFileEvidence,
    market_data_file_evidence_sha256,
)
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_sha256,
)
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_sha256,
)

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def test_compatibility_probe_exposes_no_caller_controlled_permission_clock():
    assert "permission_evaluated_at" not in inspect.signature(
        inspect_market_lab_compatibility
    ).parameters


def _evidence(source: str) -> MarketDataFileEvidence:
    return MarketDataFileEvidence(
        source=source,
        payload_sha256="a" * 64,
        provider_contract_sha256="b" * 64,
        observed_at=T0,
    )


def _authorization(
    source: str,
    *,
    permission_state: str = "GRANTED",
) -> MarketDataStorageAuthorization:
    review = _review(source, permission_state=permission_state)
    return review.storage_authorization()


def _review(
    source: str,
    *,
    permission_state: str = "GRANTED",
) -> ProviderRightsReview:
    rights = (
        "MARKET_DATA_ACCESS",
        "RESEARCH_STORAGE",
        "PRIVATE_DASHBOARD_DISPLAY",
        "DERIVED_ANALYTICS",
        "BACKTESTING",
        "PAPER_SIMULATION",
        "BACKUP_RETENTION",
        "EXCHANGE_LICENSING",
    )
    return ProviderRightsReview(
        source=source,
        market="INDIA" if "INDIA" in source else "USA",
        provider_account_sha256="d" * 64,
        provider_contract_sha256="b" * 64,
        decision_receipt_sha256="c" * 64,
        rights=tuple(
            (
                right,
                permission_state
                if right
                in {
                    "MARKET_DATA_ACCESS",
                    "RESEARCH_STORAGE",
                    "EXCHANGE_LICENSING",
                }
                else "DENIED",
            )
            for right in rights
        ),
        valid_from=T0 - timedelta(days=1),
        valid_until=T0 + timedelta(days=2),
        retain_until=T0 + timedelta(days=1),
    )


def test_absent_provider_permission_is_explicitly_not_evaluated():
    assert _evaluate_provider_permission(None, None, None, evaluated_at=None) == (
        False,
        False,
        "NOT_EVALUATED",
        None,
    )
    assert _provider_permission_binding(None, None, None) is None


@pytest.mark.parametrize("source", ["SYNTHETIC_INDIA_TEST", "SYNTHETIC_US_TEST"])
def test_permission_binding_identifies_exact_market_review_and_receipts(source):
    review = _review(source)
    authorization = review.storage_authorization()
    evidence = _evidence(source)

    assert _provider_permission_binding(authorization, evidence, review) == {
        "market": review.market,
        "provider_rights_review_sha256": provider_rights_review_sha256(review),
        "storage_authorization_sha256": (
            market_data_storage_authorization_sha256(authorization)
        ),
        "file_evidence_sha256": market_data_file_evidence_sha256(evidence),
    }


def test_permission_binding_rejects_partial_receipts():
    with pytest.raises(
        ValueError,
        match="MARKET_LAB_PROVIDER_PERMISSION_EVIDENCE_INCOMPLETE",
    ):
        _provider_permission_binding(
            _authorization("SYNTHETIC_INDIA_TEST"),
            _evidence("SYNTHETIC_INDIA_TEST"),
            None,
        )


@pytest.mark.parametrize("source", ["SYNTHETIC_INDIA_TEST", "SYNTHETIC_US_TEST"])
def test_current_digest_bound_permission_is_granted_without_payload_read(source):
    assert _evaluate_provider_permission(
        _authorization(source),
        _evidence(source),
        _review(source),
        evaluated_at=T0 + timedelta(minutes=1),
    ) == (True, True, "GRANTED", None)


@pytest.mark.parametrize(
    ("authorization", "evidence", "review", "evaluated_at"),
    [
        (
            _authorization("SYNTHETIC_INDIA_TEST"),
            None,
            _review("SYNTHETIC_INDIA_TEST"),
            T0,
        ),
        (
            None,
            _evidence("SYNTHETIC_INDIA_TEST"),
            _review("SYNTHETIC_INDIA_TEST"),
            T0,
        ),
        (
            _authorization("SYNTHETIC_INDIA_TEST"),
            _evidence("SYNTHETIC_INDIA_TEST"),
            None,
            T0,
        ),
        (
            _authorization("SYNTHETIC_INDIA_TEST"),
            _evidence("SYNTHETIC_INDIA_TEST"),
            _review("SYNTHETIC_INDIA_TEST"),
            None,
        ),
    ],
)
def test_partial_provider_permission_evidence_is_rejected(
    authorization, evidence, review, evaluated_at
):
    with pytest.raises(
        ValueError,
        match="MARKET_LAB_PROVIDER_PERMISSION_EVIDENCE_INCOMPLETE",
    ):
        _evaluate_provider_permission(
            authorization,
            evidence,
            review,
            evaluated_at=evaluated_at,
        )


def test_denied_or_mismatched_permission_is_fail_closed():
    evaluated, granted, state, reason = _evaluate_provider_permission(
        _authorization("SYNTHETIC_INDIA_TEST", permission_state="DENIED"),
        _evidence("SYNTHETIC_INDIA_TEST"),
        _review("SYNTHETIC_INDIA_TEST", permission_state="DENIED"),
        evaluated_at=T0,
    )
    assert (evaluated, granted, state) == (True, False, "DENIED")
    assert reason == "MARKET_DATA_STORAGE_PERMISSION_NOT_GRANTED"

    evaluated, granted, state, reason = _evaluate_provider_permission(
        _authorization("SYNTHETIC_INDIA_TEST"),
        _evidence("SYNTHETIC_US_TEST"),
        _review("SYNTHETIC_INDIA_TEST"),
        evaluated_at=T0,
    )
    assert (evaluated, granted, state) == (True, False, "DENIED")
    assert reason == "MARKET_DATA_STORAGE_SOURCE_MISMATCH"


def test_expired_retention_is_not_ingestion_permission():
    authorization = _authorization("SYNTHETIC_US_TEST")
    assert _evaluate_provider_permission(
        authorization,
        _evidence("SYNTHETIC_US_TEST"),
        _review("SYNTHETIC_US_TEST"),
        evaluated_at=authorization.retain_until,
    ) == (
        True,
        False,
        "DENIED",
        "MARKET_DATA_STORAGE_RETENTION_EXPIRED",
    )


def test_storage_receipt_must_match_exact_market_rights_review():
    evaluated, granted, state, reason = _evaluate_provider_permission(
        _authorization("SYNTHETIC_INDIA_TEST"),
        _evidence("SYNTHETIC_INDIA_TEST"),
        _review("OTHER_INDIA_TEST"),
        evaluated_at=T0,
    )
    assert (evaluated, granted, state) == (True, False, "DENIED")
    assert reason == "PROVIDER_RIGHTS_STORAGE_AUTHORIZATION_MISMATCH"
