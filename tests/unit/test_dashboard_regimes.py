import json
from datetime import UTC, datetime, timedelta

import pytest

from hope.api.dashboard_snapshot import build_dashboard_snapshot
from hope.api.snapshot_contract import verified_snapshot_payload
from hope.application.experiments.market_regime import RegimeDecision
from hope.domain.strategy_family import ResearchMarket, ResearchRegime
from test_dashboard_snapshot import _Connection

NOW = datetime(2026, 10, 12, tzinfo=UTC)


def fixture():
    earlier = NOW - timedelta(minutes=5)
    india = RegimeDecision(ResearchMarket.INDIA, earlier, "1" * 64, "2" * 64, ResearchRegime.RECOVERY,
                           "PERSISTENT_CLASSIFICATION", None, earlier, NOW + timedelta(minutes=5))
    usa = RegimeDecision(ResearchMarket.USA, NOW, "3" * 64, None, None, "INSUFFICIENT_SESSIONS", None)
    return build_dashboard_snapshot(_Connection(), data_classification="DISPOSABLE_LAB",
                                    expected_database="hope_disposable", synthetic_regimes=(usa, india))


def test_synthetic_regime_snapshot_has_independent_freshness_and_retains_history():
    source = fixture()
    wire = json.dumps(source).encode()
    clean, _ = verified_snapshot_payload(wire, now=NOW)
    markets = json.loads(clean)["regime_research"]["markets"]
    assert markets["INDIA"]["history"][0]["label"] == "RECOVERY"
    assert markets["INDIA"]["freshness"] == "CURRENT"
    india = {row["family"]: row["reason"] for row in markets["INDIA"]["eligibility_at_decision"]}
    assert india["VALUE_RECOVERY"] == "ELIGIBLE_FOR_RESEARCH"
    assert india["EARNINGS_DRIFT"] == "FAMILY_MARKET_INELIGIBLE"
    assert markets["USA"]["history"][0]["disposition"] == "NO_TRADE"
    assert markets["USA"]["freshness"] == "UNAVAILABLE"
    assert {row["reason"] for row in markets["USA"]["eligibility_at_decision"]} == {"REGIME_UNKNOWN"}

    aged, _ = verified_snapshot_payload(clean, now=NOW + timedelta(minutes=6))
    aged_data = json.loads(aged)
    aged_markets = aged_data["regime_research"]["markets"]
    assert aged_markets["INDIA"]["freshness"] == "STALE"
    assert aged_markets["INDIA"]["history"] == markets["INDIA"]["history"]
    assert aged_markets["INDIA"]["eligibility_at_decision"] == markets["INDIA"]["eligibility_at_decision"]
    assert aged_markets["USA"] == markets["USA"]
    assert aged_data["paper"] == json.loads(clean)["paper"]


@pytest.mark.parametrize("change", ["production", "duplicate", "future", "unsubstantiated", "forged_eligibility"])
def test_synthetic_regime_payload_rejects_bad_provenance_or_evidence(change):
    source = fixture()
    market = source["regime_research"]["markets"]["INDIA"]
    row = market["history"][0]
    if change == "production":
        source["provenance"].update(data_classification="PRODUCTION_READ_ONLY", synthetic_activity=False)
    elif change == "duplicate":
        market["history"].append(row)
    elif change == "future":
        row["decision_at"] = (NOW + timedelta(seconds=1)).isoformat()
    elif change == "forged_eligibility":
        eligible = next(item for item in market["eligibility_at_decision"] if item["family"] == "EARNINGS_DRIFT")
        eligible["reason"] = "ELIGIBLE_FOR_RESEARCH"
    else:
        row["input_sha256"] = None
    with pytest.raises(ValueError, match="HOPE_DASHBOARD_REGIME"):
        verified_snapshot_payload(json.dumps(source).encode(), now=NOW)
