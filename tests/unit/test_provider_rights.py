from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    parse_provider_rights_review,
    provider_rights_review_payload,
    provider_rights_review_sha256,
)

NOW = datetime(2026, 12, 6, 15, tzinfo=UTC)
RIGHTS = (
    ("MARKET_DATA_ACCESS", "GRANTED"),
    ("RESEARCH_STORAGE", "GRANTED"),
    ("PRIVATE_DASHBOARD_DISPLAY", "PENDING"),
    ("DERIVED_ANALYTICS", "PENDING"),
    ("BACKTESTING", "PENDING"),
    ("PAPER_SIMULATION", "PENDING"),
    ("BACKUP_RETENTION", "PENDING"),
    ("EXCHANGE_LICENSING", "PENDING"),
)


def review(**changes) -> ProviderRightsReview:
    values: dict[str, Any] = {
        "source": "SYNTHETIC_PROVIDER_TEST_ONLY",
        "market": "USA",
        "provider_contract_sha256": "a" * 64,
        "decision_receipt_sha256": "b" * 64,
        "rights": RIGHTS,
        "valid_from": NOW - timedelta(days=1),
        "valid_until": NOW + timedelta(days=31),
        "retain_until": NOW + timedelta(days=30),
    }
    values.update(changes)
    return ProviderRightsReview(**values)


def set_rights(**changes: str) -> tuple[tuple[str, str], ...]:
    values = dict(RIGHTS)
    values.update(changes)
    return tuple((name, values[name]) for name, _state in RIGHTS)


def test_partial_provider_reply_cannot_become_storage_or_display_authority():
    assessed = review()
    authorization = assessed.storage_authorization()

    assert authorization.permission_state == "PENDING"
    assert authorization.display_permitted is False
    with pytest.raises(ValueError, match="EXCHANGE_LICENSING_PENDING"):
        assessed.require("EXCHANGE_LICENSING", evaluated_at=NOW)


def test_each_use_is_separate_and_requires_an_explicit_grant():
    assessed = review(
        rights=set_rights(
            EXCHANGE_LICENSING="GRANTED",
            PRIVATE_DASHBOARD_DISPLAY="GRANTED",
            DERIVED_ANALYTICS="GRANTED",
            BACKTESTING="GRANTED",
        )
    )

    assessed.require(
        "PRIVATE_DASHBOARD_DISPLAY",
        "DERIVED_ANALYTICS",
        "BACKTESTING",
        evaluated_at=NOW,
    )
    assert assessed.storage_authorization().permission_state == "GRANTED"
    assert assessed.storage_authorization().display_permitted is True
    with pytest.raises(ValueError, match="PAPER_SIMULATION_PENDING"):
        assessed.require("PAPER_SIMULATION", evaluated_at=NOW)


def test_backup_storage_requires_its_own_grant():
    assessed = review(rights=set_rights(EXCHANGE_LICENSING="GRANTED"))

    assert assessed.storage_authorization().permission_state == "GRANTED"
    assert assessed.storage_authorization(include_backups=True).permission_state == (
        "PENDING"
    )


@pytest.mark.parametrize(
    ("state", "expected"),
    [("DENIED", "DENIED"), ("REVOKED", "REVOKED")],
)
def test_denial_and_revocation_dominate_storage_decision(state, expected):
    assessed = review(
        rights=set_rights(
            EXCHANGE_LICENSING="GRANTED",
            RESEARCH_STORAGE=state,
        )
    )

    assert assessed.storage_authorization().permission_state == expected


def test_india_and_us_reviews_are_independently_market_bound():
    usa = review(rights=set_rights(EXCHANGE_LICENSING="GRANTED"))
    india = review(market="INDIA")

    assert usa.storage_authorization().permission_state == "GRANTED"
    assert india.storage_authorization().permission_state == "PENDING"
    assert provider_rights_review_sha256(usa) != provider_rights_review_sha256(india)


def test_review_round_trip_is_canonical_and_digest_bound():
    assessed = review()
    payload = provider_rights_review_payload(assessed)

    assert parse_provider_rights_review(payload) == assessed
    assert len(provider_rights_review_sha256(assessed)) == 64


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "hope.provider-rights-review.v0"},
        {"market": "GLOBAL"},
        {"rights": {**dict(RIGHTS), "UNSCOPED_USE": "GRANTED"}},
        {"valid_from": "2026-12-05T15:00:00Z"},
        {"extra": "field"},
    ],
)
def test_parser_rejects_unknown_or_noncanonical_reviews(change):
    payload = {**provider_rights_review_payload(review()), **change}
    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_REVIEW_INVALID"):
        parse_provider_rights_review(payload)


def test_review_rejects_reordered_or_missing_rights():
    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_MATRIX_INVALID"):
        review(rights=tuple(reversed(RIGHTS)))
    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_MATRIX_INVALID"):
        review(rights=RIGHTS[:-1])


def test_review_and_retention_expire_fail_closed():
    assessed = review()
    with pytest.raises(ValueError, match="REVIEW_NOT_CURRENT"):
        assessed.require("RESEARCH_STORAGE", evaluated_at=NOW + timedelta(days=31))
    with pytest.raises(ValueError, match="RETENTION_EXPIRED"):
        assessed.require("RESEARCH_STORAGE", evaluated_at=NOW + timedelta(days=30))
