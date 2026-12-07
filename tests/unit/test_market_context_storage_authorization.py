from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    parse_provider_rights_review,
)
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
)
from hope.infrastructure.repositories.market_contexts import (
    _verify_read_side_provider_market,
    _verify_read_side_storage_authorization,
)
from hope.infrastructure.repositories.market_data_manifest import (
    build_market_data_manifest,
)

T0 = datetime(2026, 11, 29, 12, tzinfo=UTC)


def _provider_bound_manifest(
    source: str,
) -> tuple[dict[str, object], MarketDataStorageAuthorization]:
    instrument_id = uuid4()
    request = MarketDataRequest(
        source=source,
        source_symbols=("SYNTHETIC",),
        start=T0,
        end=T0 + timedelta(days=1),
        interval=timedelta(days=1),
    )
    evidence = MarketDataFileEvidence(
        source=source,
        payload_sha256="a" * 64,
        provider_contract_sha256="b" * 64,
        observed_at=T0 + timedelta(days=1, minutes=1),
    )
    review = ProviderRightsReview(
        source=source,
        market="INDIA" if "INDIA" in source else "USA",
        provider_account_sha256="8" * 64,
        provider_contract_sha256="b" * 64,
        decision_receipt_sha256="c" * 64,
        rights=(
            ("MARKET_DATA_ACCESS", "GRANTED"),
            ("RESEARCH_STORAGE", "GRANTED"),
            ("PRIVATE_DASHBOARD_DISPLAY", "PENDING"),
            ("DERIVED_ANALYTICS", "PENDING"),
            ("BACKTESTING", "PENDING"),
            ("PAPER_SIMULATION", "PENDING"),
            ("BACKUP_RETENTION", "PENDING"),
            ("EXCHANGE_LICENSING", "GRANTED"),
        ),
        valid_from=T0 - timedelta(days=1),
        valid_until=T0 + timedelta(days=31),
        retain_until=T0 + timedelta(days=30),
    )
    authorization = review.storage_authorization()
    return (
        build_market_data_manifest(
            uuid4(),
            (request,),
            identity_map={(source, "SYNTHETIC"): instrument_id},
            provider_evidence=evidence,
            provider_rights_review=review,
            storage_authorization=authorization,
        ),
        authorization,
    )


@pytest.mark.parametrize("source", ["SYNTHETIC_INDIA_TEST", "SYNTHETIC_US_TEST"])
def test_provider_bound_read_requires_exact_current_receipt_for_each_market(source):
    manifest, authorization = _provider_bound_manifest(source)

    _verify_read_side_storage_authorization(
        manifest,
        authorization,
        evaluated_at=T0 + timedelta(days=2),
    )

    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_REQUIRED"):
        _verify_read_side_storage_authorization(
            manifest,
            None,
            evaluated_at=None,
        )


def test_provider_bound_read_rejects_substituted_receipt_before_bar_access():
    manifest, authorization = _provider_bound_manifest("SYNTHETIC_INDIA_TEST")
    replacement = MarketDataStorageAuthorization(
        source=authorization.source,
        provider_contract_sha256=authorization.provider_contract_sha256,
        decision_receipt_sha256="d" * 64,
        permission_state=authorization.permission_state,
        usage_scope=authorization.usage_scope,
        valid_from=authorization.valid_from,
        valid_until=authorization.valid_until,
        retain_until=authorization.retain_until,
        display_permitted=authorization.display_permitted,
    )

    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_MISMATCH"):
        _verify_read_side_storage_authorization(
            manifest,
            replacement,
            evaluated_at=T0 + timedelta(days=2),
        )


def test_provider_bound_read_rejects_expired_retention():
    manifest, authorization = _provider_bound_manifest("SYNTHETIC_US_TEST")

    with pytest.raises(ValueError, match="STORAGE_RETENTION_EXPIRED"):
        _verify_read_side_storage_authorization(
            manifest,
            authorization,
            evaluated_at=authorization.retain_until,
        )


def test_legacy_manifest_cannot_accept_injected_storage_authority():
    provider_manifest, authorization = _provider_bound_manifest(
        "SYNTHETIC_INDIA_TEST"
    )
    legacy_manifest = {
        key: value
        for key, value in provider_manifest.items()
        if key not in {
            "provider_evidence",
            "provider_rights_review",
            "storage_authorization",
        }
    }

    _verify_read_side_storage_authorization(
        legacy_manifest,
        None,
        evaluated_at=None,
    )
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_MISMATCH"):
        _verify_read_side_storage_authorization(
            legacy_manifest,
            authorization,
            evaluated_at=T0 + timedelta(days=2),
        )


@pytest.mark.parametrize("source", ["SYNTHETIC_INDIA_TEST", "SYNTHETIC_US_TEST"])
def test_provider_provenance_without_a_storage_grant_cannot_be_read(source):
    manifest, authorization = _provider_bound_manifest(source)
    manifest.pop("storage_authorization")

    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_REQUIRED"):
        _verify_read_side_storage_authorization(manifest, None, evaluated_at=None)
    with pytest.raises(ValueError, match="STORAGE_AUTHORIZATION_REQUIRED"):
        _verify_read_side_storage_authorization(manifest, authorization, evaluated_at=T0 + timedelta(days=2))


@pytest.mark.parametrize("source", ["SYNTHETIC_INDIA_TEST", "SYNTHETIC_US_TEST"])
def test_provider_bound_read_requires_embedded_rights_review(source):
    manifest, authorization = _provider_bound_manifest(source)
    manifest.pop("provider_rights_review")

    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_REVIEW_REQUIRED"):
        _verify_read_side_storage_authorization(
            manifest,
            authorization,
            evaluated_at=T0 + timedelta(days=2),
        )


@pytest.mark.parametrize(
    ("source", "replacement_source"),
    [
        ("SYNTHETIC_INDIA_TEST", "SYNTHETIC_US_TEST"),
        ("SYNTHETIC_US_TEST", "SYNTHETIC_INDIA_TEST"),
    ],
)
def test_provider_bound_read_rejects_review_detached_from_storage_receipt(
    source,
    replacement_source,
):
    manifest, authorization = _provider_bound_manifest(source)
    replacement_manifest, _ = _provider_bound_manifest(replacement_source)
    manifest["provider_rights_review"] = replacement_manifest[
        "provider_rights_review"
    ]

    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_REVIEW_MISMATCH"):
        _verify_read_side_storage_authorization(
            manifest,
            authorization,
            evaluated_at=T0 + timedelta(days=2),
        )


@pytest.mark.parametrize(
    ("source", "valid_exchange", "foreign_exchange"),
    [
        ("SYNTHETIC_INDIA_TEST", "NSE", "NASDAQ"),
        ("SYNTHETIC_US_TEST", "NASDAQ", "BSE"),
    ],
)
def test_provider_bound_read_revalidates_complete_market_inventory(
    source,
    valid_exchange,
    foreign_exchange,
):
    manifest, _ = _provider_bound_manifest(source)
    review_payload = manifest["provider_rights_review"]
    review = parse_provider_rights_review(review_payload)
    first, second = uuid4(), uuid4()
    expected_keys = {
        (first, T0),
        (second, T0 + timedelta(days=1)),
    }

    _verify_read_side_provider_market(
        review,
        expected_keys,
        {first: valid_exchange, second: valid_exchange},
    )
    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_MARKET_SCOPE_MISMATCH"):
        _verify_read_side_provider_market(
            review,
            expected_keys,
            {first: valid_exchange, second: foreign_exchange},
        )
    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_MARKET_SCOPE_MISMATCH"):
        _verify_read_side_provider_market(
            review,
            expected_keys,
            {first: valid_exchange},
        )


def test_repository_rejects_provider_market_scope_before_bar_access(monkeypatch):
    from unittest.mock import Mock

    import hope.infrastructure.repositories.market_contexts as contexts

    manifest, authorization = _provider_bound_manifest("SYNTHETIC_US_TEST")
    universe_id, dataset_id, instrument_id = uuid4(), uuid4(), uuid4()
    expected_keys = {(instrument_id, T0)}
    monkeypatch.setattr(
        contexts,
        "_verify_read_side_evidence",
        Mock(return_value=expected_keys),
    )
    dataset = {
        "immutable": True,
        "pit_certified": True,
        "vintage_label": "sealed",
        "manifest": manifest,
        "universe_version_id": universe_id,
    }
    statements = []

    def execute(statement, parameters=None):
        sql = str(statement)
        statements.append(sql)
        result = Mock()
        if sql == "SELECT clock_timestamp()":
            result.scalar_one.return_value = T0 + timedelta(days=2)
        elif "FROM dataset_versions" in sql:
            result.mappings.return_value.first.return_value = dataset
        elif "FROM instruments" in sql:
            result.all.return_value = [
                Mock(instrument_id=instrument_id, exchange="BSE")
            ]
        else:
            raise AssertionError(f"unexpected query after market mismatch: {sql}")
        return result

    repository = contexts.PITMarketContextRepository(Mock(execute=execute))
    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_MARKET_SCOPE_MISMATCH"):
        repository.get(
            dataset_id,
            as_of=T0,
            universe_version_id=universe_id,
            instrument_ids=(instrument_id,),
            storage_authorization=authorization,
        )

    assert any("FROM instruments" in sql for sql in statements)
    assert not any("market_bars" in sql for sql in statements)


@pytest.mark.parametrize("mismatch_on_check", [2, 3, 4])
def test_repository_rechecks_market_scope_at_bar_read_boundaries(
    monkeypatch,
    mismatch_on_check,
):
    from unittest.mock import Mock

    import hope.infrastructure.repositories.market_contexts as contexts

    manifest, authorization = _provider_bound_manifest("SYNTHETIC_US_TEST")
    universe_id, dataset_id, instrument_id = uuid4(), uuid4(), uuid4()
    expected_keys = {(instrument_id, T0)}
    monkeypatch.setattr(
        contexts,
        "_verify_read_side_evidence",
        Mock(return_value=expected_keys),
    )
    for name in (
        "_verify_read_side_membership",
        "_verify_requested_instruments",
        "_verify_read_side_coverage",
    ):
        monkeypatch.setattr(contexts, name, Mock())
    dataset = {
        "immutable": True,
        "pit_certified": True,
        "vintage_label": "sealed",
        "manifest": manifest,
        "universe_version_id": universe_id,
    }
    market_checks = 0
    statements = []

    def execute(statement, parameters=None):
        nonlocal market_checks
        sql = str(statement)
        statements.append(sql)
        result = Mock()
        if sql == "SELECT clock_timestamp()":
            result.scalar_one.return_value = T0 + timedelta(days=2)
        elif "FROM dataset_versions" in sql:
            result.mappings.return_value.first.return_value = dataset
        elif "FROM instruments" in sql:
            market_checks += 1
            exchange = "BSE" if market_checks == mismatch_on_check else "NASDAQ"
            result.all.return_value = [
                Mock(instrument_id=instrument_id, exchange=exchange)
            ]
        elif "FROM universe_members" in sql:
            result.mappings.return_value = []
        elif "market_bars" in sql:
            result.all.return_value = []
            result.mappings.return_value = []
        else:
            raise AssertionError(f"unexpected query: {sql}")
        return result

    repository = contexts.PITMarketContextRepository(Mock(execute=execute))
    with pytest.raises(ValueError, match="PROVIDER_RIGHTS_MARKET_SCOPE_MISMATCH"):
        repository.get(
            dataset_id,
            as_of=T0,
            universe_version_id=universe_id,
            instrument_ids=(instrument_id,),
            storage_authorization=authorization,
        )

    assert market_checks == mismatch_on_check
    assert sum("market_bars" in sql for sql in statements) == mismatch_on_check - 2


@pytest.mark.parametrize("expire_on_check", [2, 4])
def test_repository_enforces_database_clock_at_bar_read_boundaries(
    monkeypatch, expire_on_check,
):
    from unittest.mock import Mock

    import hope.infrastructure.repositories.market_contexts as contexts

    manifest, authorization = _provider_bound_manifest("SYNTHETIC_US_TEST")
    universe_id, dataset_id, instrument_id = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(
        contexts,
        "_verify_read_side_evidence",
        Mock(return_value={(instrument_id, T0)}),
    )
    for name in (
        "_verify_read_side_membership",
        "_verify_requested_instruments",
        "_verify_read_side_coverage",
    ):
        monkeypatch.setattr(contexts, name, Mock())
    dataset = {
        "immutable": True, "pit_certified": True, "vintage_label": "sealed",
        "manifest": manifest, "universe_version_id": universe_id,
    }
    clock = iter(
        [authorization.retain_until - timedelta(seconds=1)] * (expire_on_check - 1)
        + [authorization.retain_until]
    )
    statements = []

    def execute(statement, parameters=None):
        sql = str(statement)
        statements.append(sql)
        result = Mock()
        if sql == "SELECT clock_timestamp()":
            result.scalar_one.return_value = next(clock)
        elif "FROM dataset_versions" in sql:
            result.mappings.return_value.first.return_value = dataset
        elif "FROM instruments" in sql:
            result.all.return_value = [
                Mock(instrument_id=instrument_id, exchange="NASDAQ")
            ]
        else:
            result.mappings.return_value = []
            result.all.return_value = []
        return result

    repository = contexts.PITMarketContextRepository(Mock(execute=execute))
    with pytest.raises(ValueError, match="STORAGE_RETENTION_EXPIRED"):
        repository.get(
            dataset_id, as_of=T0, universe_version_id=universe_id,
            instrument_ids=(instrument_id,), storage_authorization=authorization,
        )

    assert sum("market_bars" in sql for sql in statements) == (
        0 if expire_on_check == 2 else 2
    )

def test_sealed_manifest_rejects_intraday_cadence_before_loading_bars(monkeypatch):
    from unittest.mock import Mock

    import hope.infrastructure.repositories.market_contexts as contexts

    universe_id, dataset_id = uuid4(), uuid4()
    manifest = {"windows": [{"interval_seconds": 86400}, {"interval_seconds": 300}]}
    row = {
        "immutable": True, "pit_certified": True, "vintage_label": "sealed",
        "manifest": manifest, "manifest_hash": "a" * 64, "universe_version_id": universe_id,
    }
    connection = Mock()
    connection.execute.return_value.mappings.return_value.first.return_value = row
    verify = Mock()
    monkeypatch.setattr(contexts, "_verify_read_side_evidence", verify)
    repository = contexts.PITMarketContextRepository(connection)
    with pytest.raises(ValueError, match="MANIFEST_CADENCE_MISMATCH"):
        repository.manifest_hash(dataset_id, universe_version_id=universe_id, required_interval_seconds=86400)
    verify.assert_called_once_with(row)
    assert connection.execute.call_count == 1
    assert "market_bars" not in str(connection.execute.call_args.args[0])
    assert repository.manifest_hash(dataset_id, universe_version_id=universe_id) == "a" * 64
