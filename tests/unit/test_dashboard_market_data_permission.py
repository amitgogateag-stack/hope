from datetime import UTC, datetime, timedelta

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
            "valid_from": (NOW - timedelta(days=1)).isoformat(),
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


def test_pending_or_storage_only_provider_permission_hides_all_market_metadata():
    for value in (manifest(permission="PENDING"), manifest(display=False)):
        connection = Connection([dataset(value)])
        assert _market_data_projection(connection, NOW) == {"status": "UNAVAILABLE"}
        assert connection.aggregated is False


def test_provider_evidence_without_exact_authorization_fails_closed():
    missing = manifest()
    missing.pop("storage_authorization")
    malformed = manifest()
    malformed["storage_authorization"] = {
        **malformed["storage_authorization"],
        "display_permitted": "true",
    }
    legacy = manifest()
    legacy["storage_authorization"] = {
        key: value
        for key, value in legacy["storage_authorization"].items()
        if key != "source"
    }
    legacy["storage_authorization"]["schema"] = (
        "hope.market-data-storage-authorization.v1"
    )
    for value in (missing, malformed, legacy):
        connection = Connection([dataset(value)])
        assert _market_data_projection(connection, NOW) == {"status": "UNAVAILABLE"}
        assert connection.aggregated is False


def test_storage_authorization_identity_must_match_provider_evidence():
    for field, value in (
        ("source", "OTHER_SYNTHETIC_SOURCE"),
        ("provider_contract_sha256", "d" * 64),
    ):
        mismatched = manifest()
        mismatched["storage_authorization"] = {
            **mismatched["storage_authorization"],
            field: value,
        }
        connection = Connection([dataset(mismatched)])
        assert _market_data_projection(connection, NOW) == {"status": "UNAVAILABLE"}
        assert connection.aggregated is False


def test_expired_retention_hides_all_market_metadata():
    connection = Connection(
        [dataset(manifest(retain_until=NOW - timedelta(seconds=1)))]
    )
    assert _market_data_projection(connection, NOW) == {"status": "UNAVAILABLE"}
    assert connection.aggregated is False


def test_unsealed_or_manifest_free_rows_fail_closed_without_leaking_count():
    for value in (
        {**dataset(manifest()), "immutable": False},
        {**dataset(manifest()), "vintage_label": "staging"},
        {**dataset(manifest()), "manifest": None},
    ):
        connection = Connection([value])
        assert _market_data_projection(connection, NOW) == {"status": "UNAVAILABLE"}
        assert connection.aggregated is False
