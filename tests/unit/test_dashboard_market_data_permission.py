from datetime import UTC, datetime, timedelta

import pytest

from hope.api.dashboard_snapshot import _market_data_projection

NOW = datetime(2026, 11, 30, tzinfo=UTC)


class Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def one(self):
        return self._rows


class Connection:
    def __init__(self, datasets, aggregate=(1, NOW, NOW)):
        self.datasets = datasets
        self.aggregate = aggregate
        self.aggregated = False

    def execute(self, statement):
        if "SELECT DISTINCT" in str(statement):
            return Result(self.datasets)
        self.aggregated = True
        return Result(self.aggregate)


def manifest(*, permission="GRANTED", display=True, retain_until=None):
    retain_until = retain_until or NOW + timedelta(days=10)
    return {
        "version": 2,
        "universe_version_id": "11111111-1111-1111-1111-111111111111",
        "windows": [
            {
                "source": "SYNTHETIC_TEST_ONLY",
                "start": "2026-11-01T00:00:00+00:00",
                "end": "2026-11-02T00:00:00+00:00",
                "interval_seconds": 86400,
                "instruments": [
                    {
                        "source_symbol": "TEST",
                        "instrument_id": "22222222-2222-2222-2222-222222222222",
                    }
                ],
            }
        ],
        "provider_evidence": {
            "schema": "hope.market-data-file-evidence.v1",
            "source": "SYNTHETIC_TEST_ONLY",
            "payload_sha256": "a" * 64,
            "provider_contract_sha256": "b" * 64,
            "observed_at": "2026-11-03T00:00:00+00:00",
        },
        "storage_authorization": {
            "schema": "hope.market-data-storage-authorization.v2",
            "source": "SYNTHETIC_TEST_ONLY",
            "provider_contract_sha256": "b" * 64,
            "decision_receipt_sha256": "c" * 64,
            "permission_state": permission,
            "usage_scope": "RESEARCH_STORAGE",
            "valid_from": (NOW - timedelta(days=40)).isoformat(),
            "valid_until": (NOW + timedelta(days=20)).isoformat(),
            "retain_until": retain_until.isoformat(),
            "display_permitted": display,
        },
    }


def dataset(value):
    return {
        "dataset_version_id": "33333333-3333-3333-3333-333333333333",
        "immutable": True,
        "vintage_label": "sealed",
        "manifest": value,
    }


def test_current_explicit_display_permission_allows_aggregate_only_projection():
    connection = Connection([dataset(manifest())])

    assert _market_data_projection(connection, NOW) == {
        "bar_count": 1,
        "latest_event_at": NOW.isoformat(),
        "latest_available_at": NOW.isoformat(),
        "freshness_policy": "UNKNOWN",
    }
    assert connection.aggregated is True


@pytest.mark.parametrize(("value", "reason"), [
    (manifest(permission="PENDING"), "PROVIDER_PERMISSION_NOT_GRANTED"),
    (manifest(display=False), "PROVIDER_DISPLAY_NOT_PERMITTED"),
])
def test_pending_or_storage_only_provider_permission_hides_all_market_metadata(value, reason):
    connection = Connection([dataset(value)])
    assert _market_data_projection(connection, NOW) == {
        "status": "UNAVAILABLE",
        "reason": reason,
    }
    assert connection.aggregated is False


def test_provider_evidence_without_exact_authorization_fails_closed():
    missing = manifest()
    missing.pop("storage_authorization")
    malformed = manifest()
    malformed["storage_authorization"] = {
        **malformed["storage_authorization"],
        "display_permitted": "true",
    }
    for value, reason in (
        (missing, "PROVIDER_AUTHORIZATION_REQUIRED"),
        (malformed, "PROVIDER_AUTHORIZATION_INVALID"),
    ):
        connection = Connection([dataset(value)])
        assert _market_data_projection(connection, NOW) == {
            "status": "UNAVAILABLE",
            "reason": reason,
        }
        assert connection.aggregated is False


def test_expired_retention_hides_all_market_metadata():
    connection = Connection(
        [dataset(manifest(retain_until=NOW - timedelta(seconds=1)))]
    )
    assert _market_data_projection(connection, NOW) == {
        "status": "UNAVAILABLE",
        "reason": "PROVIDER_RETENTION_EXPIRED",
    }
    assert connection.aggregated is False


def test_unsealed_or_manifest_free_rows_fail_closed_without_leaking_count():
    for value, reason in (
        ({**dataset(manifest()), "immutable": False}, "DATASET_NOT_SEALED"),
        ({**dataset(manifest()), "vintage_label": "staging"}, "DATASET_NOT_SEALED"),
        ({**dataset(manifest()), "manifest": None}, "MANIFEST_INVALID"),
    ):
        connection = Connection([value])
        assert _market_data_projection(connection, NOW) == {
            "status": "UNAVAILABLE",
            "reason": reason,
        }
        assert connection.aggregated is False


@pytest.mark.parametrize("field,value", [
    ("source", "OTHER_PROVIDER"),
    ("provider_contract_sha256", "d" * 64),
    ("valid_from", (NOW - timedelta(days=1)).isoformat()),
    ("schema", "hope.market-data-storage-authorization.v1"),
])
def test_display_rejects_unbound_or_legacy_provider_grant(field, value):
    payload = manifest()
    payload["storage_authorization"][field] = value
    connection = Connection([dataset(payload)])
    assert _market_data_projection(connection, NOW) == {
        "status": "UNAVAILABLE",
        "reason": "PROVIDER_AUTHORIZATION_INVALID",
    }
    assert connection.aggregated is False


def test_future_market_timestamp_is_bounded_without_exposing_timestamp():
    future = NOW + timedelta(seconds=1)
    connection = Connection([dataset(manifest())], aggregate=(1, future, future))

    assert _market_data_projection(connection, NOW) == {
        "status": "UNAVAILABLE",
        "reason": "FUTURE_MARKET_TIMESTAMP",
    }
    assert future.isoformat() not in str(_market_data_projection(connection, NOW))
