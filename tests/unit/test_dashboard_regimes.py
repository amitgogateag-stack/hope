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

@pytest.mark.parametrize("bad_field,bad_value", [
    ("currency", "USD"), ("net_exposure", "151"), ("gross_pnl", "25"),
    ("regime_input_sha256", "9" * 64),
])
def test_synthetic_portfolio_evidence_reconciles_and_rejects_mutation(bad_field, bad_value):
    from hope.api.dashboard_regime_portfolio import verify_portfolio_at_decision

    decision = fixture()["regime_research"]["markets"]["INDIA"]["history"][0]
    portfolio = {
        "as_of": decision["decision_at"], "currency": "INR", "scope_sha256": "3" * 64,
        "regime_input_sha256": decision["input_sha256"], "long_gross_exposure": "400",
        "short_gross_exposure": "250", "net_exposure": "150", "gross_to_equity": "0.65",
        "cash_to_equity": "0.85", "drawdown": "0.2", "max_exit_bars_at_observed_volume": None,
        "cash": "850", "equity": "1000", "total_pnl": "20", "commissions": "2",
        "realized_pnl": "0", "unrealized_pnl": "22", "gross_pnl": "22",
        "sectors": [
            {"sector": "FINANCIALS", "long_exposure": "0", "short_exposure": "250"},
            {"sector": "TECHNOLOGY", "long_exposure": "400", "short_exposure": "0"},
        ],
    }
    assert verify_portfolio_at_decision(portfolio, market=ResearchMarket.INDIA, decision=decision) == portfolio
    portfolio[bad_field] = bad_value
    with pytest.raises(ValueError, match="HOPE_DASHBOARD_PORTFOLIO"):
        verify_portfolio_at_decision(portfolio, market=ResearchMarket.INDIA, decision=decision)

def test_regime_snapshot_verifies_with_os_python_without_site_packages():
    from pathlib import Path
    import subprocess
    import sys

    source = Path(__file__).resolve().parents[2] / "src"
    program = (
        "import sys; from datetime import UTC, datetime; "
        f"sys.path.insert(0, {str(source)!r}); "
        "from hope.api.snapshot_contract import verified_snapshot_payload; "
        "payload, _ = verified_snapshot_payload(sys.stdin.buffer.read(), "
        "now=datetime(2026, 10, 12, tzinfo=UTC)); "
        "assert b'ELIGIBLE_FOR_RESEARCH' in payload; "
        "assert 'pydantic' not in sys.modules and 'sqlalchemy' not in sys.modules"
    )
    result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", program],
                            input=json.dumps(fixture()).encode(), capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()
