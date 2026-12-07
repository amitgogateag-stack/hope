from datetime import UTC, datetime, timedelta
import json
import os
from threading import Thread
from urllib.request import ProxyHandler, build_opener

import pytest

from hope.api.dashboard_snapshot import _market_data_projection
from hope.api import dashboard_server, snapshot_contract
from hope.api.snapshot_contract import verified_snapshot_payload
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_payload,
)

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

    def scalar_one(self):
        return self._rows


class Connection:
    def __init__(self, datasets, aggregate=(1, NOW, NOW), wall_clock=NOW):
        self.datasets = datasets
        self.aggregate = aggregate
        self.aggregated = False
        self.wall_clock = wall_clock

    def execute(self, statement):
        if "SELECT DISTINCT" in str(statement):
            return Result(self.datasets)
        if "clock_timestamp()" in str(statement):
            return Result(self.wall_clock)
        self.aggregated = True
        return Result(self.aggregate)


def manifest(*, permission="GRANTED", display=True, retain_until=None):
    retain_until = retain_until or NOW + timedelta(days=10)
    states = {
        "MARKET_DATA_ACCESS": permission,
        "RESEARCH_STORAGE": "GRANTED",
        "PRIVATE_DASHBOARD_DISPLAY": "GRANTED" if display else "PENDING",
        "DERIVED_ANALYTICS": "PENDING",
        "BACKTESTING": "PENDING",
        "PAPER_SIMULATION": "PENDING",
        "BACKUP_RETENTION": "PENDING",
        "EXCHANGE_LICENSING": "GRANTED",
    }
    review = ProviderRightsReview(
        source="SYNTHETIC_TEST_ONLY",
        market="USA",
        provider_account_sha256="8" * 64,
        provider_contract_sha256="b" * 64,
        decision_receipt_sha256="c" * 64,
        rights=tuple(states.items()),
        valid_from=NOW - timedelta(days=40),
        valid_until=NOW + timedelta(days=20),
        retain_until=retain_until,
    )
    authorization = review.storage_authorization()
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
        "provider_rights_review": provider_rights_review_payload(review),
        "storage_authorization": {
            "schema": "hope.market-data-storage-authorization.v2",
            "source": authorization.source,
            "provider_contract_sha256": authorization.provider_contract_sha256,
            "decision_receipt_sha256": authorization.decision_receipt_sha256,
            "permission_state": authorization.permission_state,
            "usage_scope": authorization.usage_scope,
            "valid_from": authorization.valid_from.isoformat(),
            "valid_until": authorization.valid_until.isoformat(),
            "retain_until": authorization.retain_until.isoformat(),
            "display_permitted": authorization.display_permitted,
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
        "display_valid_until": (NOW + timedelta(days=10)).isoformat(),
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


def test_storage_receipt_without_full_rights_review_fails_closed():
    missing = manifest()
    missing.pop("provider_rights_review")
    connection = Connection([dataset(missing)])

    assert _market_data_projection(connection, NOW) == {
        "status": "UNAVAILABLE",
        "reason": "PROVIDER_AUTHORIZATION_REQUIRED",
    }
    assert connection.aggregated is False


def test_display_rejects_review_detached_from_storage_authorization():
    detached = manifest()
    detached["provider_rights_review"]["market"] = "INDIA"
    connection = Connection([dataset(detached)])

    assert _market_data_projection(connection, NOW) == {
        "status": "UNAVAILABLE",
        "reason": "PROVIDER_AUTHORIZATION_INVALID",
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


def test_retention_expiry_during_read_hides_previously_authorized_metadata():
    cutoff = NOW + timedelta(seconds=1)
    connection = Connection([dataset(manifest(retain_until=cutoff))], wall_clock=cutoff)

    assert _market_data_projection(connection, NOW) == {
        "status": "UNAVAILABLE",
        "reason": "PROVIDER_RETENTION_EXPIRED",
    }


def _saved_snapshot(projection):
    return json.dumps({
        "schema_version": 1,
        "source": "hope_postgresql",
        "generated_at": NOW.isoformat(),
        "research": {"run_count": 1},
        "paper": {"environment_state": "HALTED", "job_runs": {"total": 0, "claimed": 0, "failed": 0, "succeeded": 0}},
        "projections": {"market_data": {"status": "AVAILABLE", **projection}},
    }).encode()


def test_saved_snapshot_hides_market_metadata_when_display_window_ends():
    cutoff = NOW + timedelta(seconds=1)
    connection = Connection([dataset(manifest(retain_until=cutoff))])
    payload = _saved_snapshot(_market_data_projection(connection, NOW))

    still_valid = json.loads(verified_snapshot_payload(payload, now=NOW)[0])
    assert still_valid["projections"]["market_data"]["bar_count"] == 1
    expired = json.loads(verified_snapshot_payload(payload, now=cutoff)[0])
    assert expired["projections"]["market_data"] == {"status": "UNAVAILABLE", "reason": "PROVIDER_RETENTION_EXPIRED"}
    assert expired["paper"] == still_valid["paper"]


@pytest.mark.skipif(os.name != "posix", reason="Dashboard snapshot reads require private POSIX file modes")
def test_loopback_dashboard_withholds_saved_provider_projection_at_cutoff(tmp_path, monkeypatch):
    class Clock(datetime):
        value = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.value.astimezone(tz)

    cutoff = NOW + timedelta(seconds=1)
    projection = _market_data_projection(Connection([dataset(manifest(retain_until=cutoff))]), NOW)
    path = tmp_path / "snapshot.json"
    path.write_bytes(_saved_snapshot(projection))
    path.chmod(0o600)
    monkeypatch.setattr(snapshot_contract, "datetime", Clock)
    monkeypatch.setattr(dashboard_server, "datetime", Clock)
    opener = build_opener(ProxyHandler({}))
    with dashboard_server.DashboardHTTPServer(0, tmp_path / "preview.html", path) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/snapshot.json"
        try:
            with opener.open(url, timeout=3) as response:
                assert "no-store" in response.headers["Cache-Control"]
                current = json.load(response)
            Clock.value = cutoff
            with opener.open(url, timeout=3) as response:
                assert "no-store" in response.headers["Cache-Control"]
                expired = json.load(response)
        finally:
            server.shutdown()
            thread.join(timeout=3)
    assert current["projections"]["market_data"]["bar_count"] == 1
    assert expired["projections"]["market_data"] == {"status": "UNAVAILABLE", "reason": "PROVIDER_RETENTION_EXPIRED"}
    assert expired["paper"] == current["paper"]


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
