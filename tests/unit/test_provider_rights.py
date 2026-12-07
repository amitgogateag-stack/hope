from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from hope.domain.strategy.candidates import StrategyMarket
from hope.infrastructure.certified_paper import (
    CertifiedPaperDefinition,
    CertifiedResearchPaperWork,
)
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    parse_provider_rights_review,
    provider_rights_review_payload,
    provider_rights_review_sha256,
    require_provider_rights_use,
    validate_provider_rights_storage_authorization,
)
from hope.infrastructure.market_data.storage_authorization import (
    market_data_storage_authorization_sha256,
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
        "provider_account_sha256": "f" * 64,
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


def test_compiled_storage_authorization_binds_exact_market_review():
    rights = set_rights(EXCHANGE_LICENSING="GRANTED")
    usa = review(rights=rights)
    india = review(market="INDIA", rights=rights)
    usa_authorization = usa.storage_authorization()
    india_authorization = india.storage_authorization()

    assert usa_authorization.decision_receipt_sha256 == (
        provider_rights_review_sha256(usa)
    )
    assert india_authorization.decision_receipt_sha256 == (
        provider_rights_review_sha256(india)
    )
    assert market_data_storage_authorization_sha256(usa_authorization) != (
        market_data_storage_authorization_sha256(india_authorization)
    )


def test_compiled_storage_authorization_binds_underlying_decision_receipt():
    first = review(rights=set_rights(EXCHANGE_LICENSING="GRANTED"))
    replacement = review(
        rights=set_rights(EXCHANGE_LICENSING="GRANTED"),
        decision_receipt_sha256="c" * 64,
    )

    assert first.storage_authorization().decision_receipt_sha256 != (
        replacement.storage_authorization().decision_receipt_sha256
    )


def test_compiled_storage_authorization_binds_opaque_provider_account():
    first = review(rights=set_rights(EXCHANGE_LICENSING="GRANTED"))
    other_account = review(
        rights=set_rights(EXCHANGE_LICENSING="GRANTED"),
        provider_account_sha256="e" * 64,
    )

    assert provider_rights_review_sha256(first) != (
        provider_rights_review_sha256(other_account)
    )
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_MISMATCH"):
        validate_provider_rights_storage_authorization(
            other_account,
            first.storage_authorization(),
        )


def test_storage_authorization_context_requires_exact_review_and_backup_scope():
    assessed = review(rights=set_rights(EXCHANGE_LICENSING="GRANTED"))
    authorization = assessed.storage_authorization()

    validate_provider_rights_storage_authorization(assessed, authorization)
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_MISMATCH"):
        validate_provider_rights_storage_authorization(
            review(market="INDIA", rights=assessed.rights),
            authorization,
        )
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_MISMATCH"):
        validate_provider_rights_storage_authorization(
            assessed,
            authorization,
            include_backups=True,
        )


def test_downstream_use_requires_exact_market_and_explicit_rights():
    assessed = review(
        rights=set_rights(
            EXCHANGE_LICENSING="GRANTED",
            DERIVED_ANALYTICS="GRANTED",
            BACKTESTING="GRANTED",
        )
    )
    authorization = assessed.storage_authorization()

    require_provider_rights_use(
        assessed,
        authorization,
        market="USA",
        rights=("DERIVED_ANALYTICS", "BACKTESTING"),
        evaluated_at=NOW,
    )
    with pytest.raises(ValueError, match="MARKET_SCOPE_MISMATCH"):
        require_provider_rights_use(
            assessed,
            authorization,
            market="INDIA",
            rights=("BACKTESTING",),
            evaluated_at=NOW,
        )
    with pytest.raises(ValueError, match="PAPER_SIMULATION_PENDING"):
        require_provider_rights_use(
            assessed,
            authorization,
            market="USA",
            rights=("PAPER_SIMULATION",),
            evaluated_at=NOW,
        )


@pytest.mark.parametrize(
    "missing",
    ["MARKET_DATA_ACCESS", "RESEARCH_STORAGE", "EXCHANGE_LICENSING"],
)
def test_downstream_use_requires_foundational_data_rights(missing):
    assessed = review(
        rights=set_rights(
            MARKET_DATA_ACCESS=(
                "PENDING" if missing == "MARKET_DATA_ACCESS" else "GRANTED"
            ),
            RESEARCH_STORAGE=(
                "PENDING" if missing == "RESEARCH_STORAGE" else "GRANTED"
            ),
            EXCHANGE_LICENSING=(
                "PENDING" if missing == "EXCHANGE_LICENSING" else "GRANTED"
            ),
            DERIVED_ANALYTICS="GRANTED",
            BACKTESTING="GRANTED",
        )
    )

    with pytest.raises(ValueError, match=f"PROVIDER_RIGHT_{missing}_PENDING"):
        require_provider_rights_use(
            assessed,
            assessed.storage_authorization(),
            market="USA",
            rights=("DERIVED_ANALYTICS", "BACKTESTING"),
            evaluated_at=NOW,
        )


def test_downstream_use_requires_a_specific_use_right():
    assessed = review(
        rights=set_rights(
            MARKET_DATA_ACCESS="GRANTED",
            RESEARCH_STORAGE="GRANTED",
            EXCHANGE_LICENSING="GRANTED",
        )
    )

    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_REQUIRED"):
        require_provider_rights_use(
            assessed,
            assessed.storage_authorization(),
            market="USA",
            rights=(),
            evaluated_at=NOW,
        )


def test_provider_backed_paper_work_requires_review_authorization_pair():
    assessed = review(rights=set_rights(EXCHANGE_LICENSING="GRANTED"))
    definition = CertifiedPaperDefinition("SYNTHETIC", "c" * 40, lambda _: None, lambda _: None)
    values = (
        uuid4(),
        StrategyMarket.USA,
        uuid4(),
        "synthetic-decision",
        uuid4(),
        definition,
    )

    with pytest.raises(TypeError, match="PROVIDER_RIGHTS_PAIR_REQUIRED"):
        CertifiedResearchPaperWork(
            *values,
            lab_storage_authorization=assessed.storage_authorization(),
        )
    work = CertifiedResearchPaperWork(
        *values,
        lab_storage_authorization=assessed.storage_authorization(),
        provider_rights_review=assessed,
    )
    assert work.provider_rights_review is assessed


def test_review_round_trip_is_canonical_and_digest_bound():
    assessed = review()
    payload = provider_rights_review_payload(assessed)

    assert payload["schema"] == "hope.provider-rights-review.v2"
    assert payload["provider_account_sha256"] == assessed.provider_account_sha256
    assert parse_provider_rights_review(payload) == assessed
    assert len(provider_rights_review_sha256(assessed)) == 64


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "hope.provider-rights-review.v1"},
        {"provider_account_sha256": "not-a-digest"},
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
