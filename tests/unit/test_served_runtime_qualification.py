from __future__ import annotations

import hashlib
import json
import os
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import hope.api.served_runtime_qualification as qualification
from hope.application.experiments.ranking_publication import ranking_publication_receipt
from hope.application.experiments.regime_hypotheses import (
    HYPOTHESES as REGIME_HYPOTHESES,
)
from hope.application.experiments.research_runs import research_result_fingerprint
from hope.application.experiments.strategy_ranking import rank_hypothesis_studies
from hope.api.served_runtime_qualification import (
    HYPOTHESES,
    MARKETS,
    REGIMES,
    SCENARIOS,
    verify,
)
from hope.domain.strategy_family import ResearchMarket, ResearchRegime
from test_strategy_ranking import _policy, _study
from test_synthetic_receipt_bundle import _receipt as _scenario_receipt


SOURCE = "a" * 40
TESTED = "b" * 40


def _result_evidence(point: datetime, *, filled: bool) -> tuple[dict, str, dict]:
    experiment_id = "M2-VARIANT-00000000-0000-4000-8000-000000000001"
    strategy_version_id = "00000000-0000-4000-8000-000000000002"
    configuration_hash = "1" * 64
    research_provenance = {
        "experiment_id": experiment_id,
        "strategy_version_id": strategy_version_id,
        "dataset_version_id": "00000000-0000-4000-8000-000000000004",
        "universe_version_id": "00000000-0000-4000-8000-000000000005",
        "universe_membership_hash": "2" * 64,
        "market_data_manifest_hash": "3" * 64,
        "configuration_hash": configuration_hash,
        "environment": "BACKTEST",
        "as_of": point.isoformat(),
    }
    provenance_text = json.dumps(
        research_provenance, sort_keys=True, separators=(",", ":"),
    )
    research_provenance["run_fingerprint"] = hashlib.sha256(
        provenance_text.encode(),
    ).hexdigest()
    valuations = []
    for index in range(41):
        final = filled and index == 40
        valuations.append({
            "as_of": (point - timedelta(minutes=40 - index)).isoformat(),
            "cash": "799.75996" if final else "1000",
            "market_value": "200" if final else "0",
            "realized_pnl": "0",
            "unrealized_pnl": "-0.04" if final else "0",
            "commissions": "0.20004" if final else "0",
            "equity": "999.75996" if final else "1000",
            "total_pnl": "-0.24004" if final else "0",
        })
    backtest = {
        "schema": "hope.backtest-result.v1",
        "result": {
            "initial_cash": "1000",
            "final_state": {
                "cash": "799.75996" if filled else "1000",
                "positions": {},
            },
            "events": [],
            "valuations": valuations,
            "metrics": {
                "initial_equity": "1000",
                "final_equity": "999.75996" if filled else "1000",
                "total_pnl": "-0.24004" if filled else "0",
                "total_return": "-0.00024004" if filled else "0",
                "max_drawdown": "0.00024004" if filled else "0",
                "volatility": "0",
                "sharpe": "0",
                "downside_deviation": "0",
                "sortino": "0",
            },
            "unfilled_order_ids": [],
            "decisions": [],
        },
    }
    canonical, fingerprint = research_result_fingerprint({
        "schema": "hope.certified-backtest-result.v3",
        "execution_provenance": {
            "experiment_id": experiment_id,
            "strategy_version_id": strategy_version_id,
            "strategy_id": "00000000-0000-4000-8000-000000000003",
            "strategy_version": "v1",
            "code_commit": "m2-synthetic-fixture",
            "configuration_hash": configuration_hash,
        },
        "research_provenance": research_provenance,
        "backtest": backtest,
    })
    points = [
        [valuations[index]["as_of"], valuations[index]["equity"]]
        for index in (
            item * 40 // 31 for item in range(32)
        )
    ]
    return canonical, fingerprint, {"valuation_count": 41, "points": points}


def _write(path: Path, value: object) -> bytes:
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    path.write_bytes(raw)
    return raw


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _rebind_evidence(
    directory: Path, summary: dict[str, object], evidence: dict[str, object],
) -> None:
    raw = _write(directory / "evidence.json", evidence)
    summary["evidence_sha256"] = hashlib.sha256(raw).hexdigest()
    metrics = json.loads((directory / "metrics.json").read_bytes())
    metrics["evidence_sha256"] = summary["evidence_sha256"]
    metrics_raw = _write(directory / "metrics.json", metrics)
    summary["metrics_sha256"] = hashlib.sha256(metrics_raw).hexdigest()
    _write(directory / "qualification.json", summary)


def _bundle(path: Path) -> dict[str, object]:
    path.mkdir(mode=0o755)
    receipts: dict[str, str] = {}
    receipt_hashes: dict[str, str] = {}
    metric_cases: dict[str, dict[str, object]] = {}
    for name, (market, scenario) in sorted(SCENARIOS.items()):
        value = _scenario_receipt(
            market,
            scenario,
            source_commit=SOURCE,
            tested_commit=TESTED,
        )
        receipt = _canonical(value) + "\n"
        receipts[name] = receipt
        receipt_hashes[name] = hashlib.sha256(receipt.encode()).hexdigest()
        point_in_time = value["snapshot"]["projections"]["market_data"]["latest_event_at"]
        point = datetime.fromisoformat(point_in_time)
        filled = scenario == "FILLED"
        canonical_result, result_fingerprint, curve = _result_evidence(
            point, filled=filled,
        )
        metric_cases[name] = {
            "canonical_result": canonical_result,
            "backtest_commissions": "0.20004" if filled else "0",
            "backtest_realized_pnl": "0",
            "backtest_unrealized_pnl": "-0.04" if filled else "0",
            "equity_curve": curve,
            "max_drawdown": "0.00024004" if filled else "0",
            "point_in_time_as_of": point_in_time,
            "research_evidence_recorded_at": value["snapshot"]["generated_at"],
            "result_fingerprint": result_fingerprint,
            "simulated_outcome": scenario,
            "simulated_reason": {
                "FILLED": "PORTFOLIO_RISK_APPROVED",
                "NO_TRADE": "NO_SIGNAL",
                "RISK_BLOCKED": "MAX_POSITION_NOTIONAL_EXCEEDED",
            }[scenario],
            "total_return": value["research_summary"]["total_return"],
            "trade_analytics": {
                "completed_trades": 0,
                "gross_loss": "0",
                "gross_profit": "0",
                "net_loss": "0",
                "net_profit": "0",
                "net_profit_factor": None,
                "turnover": "200.04" if filled else "0",
            },
            "unfilled_orders": 0,
        }
    manifest = _canonical({
        "independent_production_admission": False,
        "live_enabled": False,
        "operational_paper": False,
        "receipts": receipt_hashes,
        "schema_version": 1,
        "scope": "SYNTHETIC_LAB_RECEIPT_BUNDLE",
        "source_commit": SOURCE,
        "tested_commit": TESTED,
    })
    regime_evidence: dict[str, dict[str, object]] = {}
    holdout_evidence: dict[str, dict[str, dict[str, object]]] = {}
    ranking_evidence: dict[str, dict[str, dict[str, object]]] = {}
    for market in MARKETS:
        generated = "2026-10-12T10:00:00+00:00"
        projection = {
            "schema": "hope.dashboard.synthetic-regimes.v1",
            "markets": {
                name: {"freshness": "UNAVAILABLE", "history": []}
                for name in MARKETS
            },
        }
        projection["markets"][market]["history"].append({
            "decision_at": generated,
            "label": "UNKNOWN",
            "reason": "INSUFFICIENT_SESSIONS",
            "disposition": "NO_TRADE",
            "config_sha256": "1" * 64,
            "input_sha256": None,
            "session_end": None,
            "fresh_until": None,
        })
        regime_receipt = _canonical({
            "generated_at": generated,
            "market": market,
            "postgres_major": 16,
            "projection": projection,
            "schema": "hope.synthetic-regime-receipt.v1",
            "source_commit": SOURCE,
            "tested_commit": TESTED,
        })
        regime_evidence[market] = {
            "receipt": regime_receipt,
            "sha256": hashlib.sha256(regime_receipt.encode()).hexdigest(),
        }
        holdout_evidence[market] = {}
        for hypothesis in HYPOTHESES:
            regime, family = REGIME_HYPOTHESES[
                next(item for item in REGIME_HYPOTHESES if item.value == hypothesis)
            ]
            holdout = _canonical({
                "folds": [{
                    "bars_sha256": "2" * 64,
                    "decisions": [],
                    "end": "2026-10-12T11:00:00+00:00",
                    "fills": [],
                    "measurements": {"completed_trades": "0"},
                    "start": "2026-10-12T10:00:00+00:00",
                    "trace": [],
                }],
                "hypothesis": hypothesis,
                "market": market,
                "minimum_completed_trades": 1,
                "regime": regime.value,
                "sample_sufficient": False,
                "schema": "hope.research.synthetic-hypothesis-evidence.v1",
                "strategy_family": family,
                "study_sha256": "3" * 64,
            })
            holdout_evidence[market][hypothesis] = {
                "evidence": holdout,
                "sha256": hashlib.sha256(holdout.encode()).hexdigest(),
                "source_commit": SOURCE,
                "tested_commit": TESTED,
            }
        ranking_evidence[market] = {}
        for regime in REGIMES:
            market_value = ResearchMarket(market)
            regime_value = ResearchRegime(regime)
            hypothesis = next(
                item for item, (expected, _) in REGIME_HYPOTHESES.items()
                if expected is regime_value
            )
            studies = (
                _study("a", market=market_value, hypothesis=hypothesis),
                _study(
                    "b", market=market_value, hypothesis=hypothesis,
                    returns=(".02", ".03"),
                ),
            )
            policy = _policy(
                *studies, market=market_value, regime=regime_value,
            )
            result = rank_hypothesis_studies(
                policy, studies, expected_policy_sha256=policy.digest,
            )
            ranking = ranking_publication_receipt(
                policy, result, studies,
                source_commit=SOURCE, tested_commit=TESTED,
            )
            ranking_evidence[market][regime] = {
                "receipt": ranking,
                "sha256": hashlib.sha256(ranking.encode()).hexdigest(),
            }
    evidence = {
        "schema": "hope.synthetic-preview.v1",
        "manifest": manifest,
        "receipts": receipts,
        "regime_evidence": regime_evidence,
        "holdout_evidence": holdout_evidence,
        "ranking_evidence": ranking_evidence,
    }
    evidence_raw = _write(path / "evidence.json", evidence)
    metrics_raw = _write(path / "metrics.json", {
        "cases": metric_cases,
        "evidence_sha256": hashlib.sha256(evidence_raw).hexdigest(),
    })
    inventory = [
        ["hope", 16384, "hope"], ["postgres", 5, "postgres"],
    ]
    inventory_before_raw = _write(
        path / "database-inventory-before.json", inventory,
    )
    inventory_after_raw = _write(
        path / "database-inventory-after.json", inventory,
    )
    summary: dict[str, object] = {
        "admission_authority": False,
        "database_inventory_before_sha256": hashlib.sha256(
            inventory_before_raw
        ).hexdigest(),
        "database_inventory_after_sha256": hashlib.sha256(
            inventory_after_raw
        ).hexdigest(),
        "database_inventory_unchanged": True,
        "evidence_sha256": hashlib.sha256(evidence_raw).hexdigest(),
        "holdout_studies": 8,
        "live_enabled": False,
        "metrics_sha256": hashlib.sha256(metrics_raw).hexdigest(),
        "operational_paper": False,
        "postgres_major": 16,
        "ranking_publications": 8,
        "regime_markets": 2,
        "scenario_receipts": 6,
        "schema": "hope.synthetic-served-runtime-qualification.v2",
        "source_commit": SOURCE,
        "tested_commit": TESTED,
    }
    _write(path / "qualification.json", summary)
    return summary


def test_verifies_complete_digest_bound_bundle(tmp_path: Path) -> None:
    expected = _bundle(tmp_path / "bundle")
    assert verify(
        tmp_path / "bundle",
        source_commit=SOURCE,
        tested_commit=TESTED,
        postgres_major=16,
    ) == expected


def test_bounds_oversized_qualification_directory_enumeration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inspected = 0

    def entries():
        nonlocal inspected
        for index in range(1_000):
            inspected += 1
            yield SimpleNamespace(name=f"unexpected-{index}.json")

    monkeypatch.setattr(os, "scandir", lambda _fd: nullcontext(entries()))
    with pytest.raises(ValueError, match="qualification file set mismatch"):
        verify(
            tmp_path,
            source_commit=SOURCE,
            tested_commit=TESTED,
            postgres_major=16,
        )
    assert inspected == len(qualification.FILES) + 1


def test_rejects_qualification_directory_inventory_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path / "bundle"
    _bundle(directory)
    original = qualification._bounded_directory_names
    calls = 0

    def changing_inventory(directory_fd: int) -> list[str]:
        nonlocal calls
        calls += 1
        names = original(directory_fd)
        return names if calls != 2 else [*names, "unexpected.json"]

    monkeypatch.setattr(
        qualification, "_bounded_directory_names", changing_inventory,
    )
    with pytest.raises(
        ValueError, match="qualification directory changed during validation",
    ):
        verify(
            directory,
            source_commit=SOURCE,
            tested_commit=TESTED,
            postgres_major=16,
        )


def test_pins_qualification_directory_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path / "bundle"
    expected = _bundle(directory)
    replacement = tmp_path / "replacement"
    _bundle(replacement)
    (replacement / "evidence.json").write_bytes(b"{}\n")
    pinned = tmp_path / "pinned"
    original = qualification._bounded_directory_names
    calls = 0

    def replace_path_after_inventory(directory_fd: int) -> list[str]:
        nonlocal calls
        calls += 1
        names = original(directory_fd)
        if calls == 1:
            directory.rename(pinned)
            replacement.rename(directory)
        return names

    monkeypatch.setattr(
        qualification, "_bounded_directory_names", replace_path_after_inventory,
    )
    assert verify(
        directory,
        source_commit=SOURCE,
        tested_commit=TESTED,
        postgres_major=16,
    ) == expected


@pytest.mark.parametrize("fault", [
    "evidence", "missing_metrics", "paper", "inventory", "identity", "matrix",
    "nested_payload", "regime_authority", "holdout_authority",
    "ranking_authority", "scenario_semantic", "metrics_semantic",
    "metrics_authority", "result_fingerprint", "result_provenance",
    "inventory_changed", "extra_file",
])
def test_rejects_incomplete_or_forged_bundle(tmp_path: Path, fault: str) -> None:
    directory = tmp_path / "bundle"
    summary = _bundle(directory)
    if fault == "evidence":
        (directory / "evidence.json").write_text("{}\n", encoding="utf-8")
    elif fault == "missing_metrics":
        (directory / "metrics.json").unlink()
    elif fault == "paper":
        summary["operational_paper"] = True
        _write(directory / "qualification.json", summary)
    elif fault == "inventory":
        rows = [["hope", 16384, "hope"], ["hope", 16385, "hope"]]
        raw = _write(directory / "database-inventory-before.json", rows)
        summary["database_inventory_before_sha256"] = hashlib.sha256(
            raw
        ).hexdigest()
        _write(directory / "qualification.json", summary)
    elif fault == "inventory_changed":
        rows = [["hope", 16384, "hope"], ["postgres", 6, "postgres"]]
        raw = _write(directory / "database-inventory-after.json", rows)
        summary["database_inventory_after_sha256"] = hashlib.sha256(
            raw
        ).hexdigest()
        _write(directory / "qualification.json", summary)
    elif fault == "identity":
        summary["source_commit"] = "c" * 40
        _write(directory / "qualification.json", summary)
    elif fault == "matrix":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        del evidence["ranking_evidence"]["USA"]["SIDEWAYS"]
        summary["ranking_publications"] = 7
        _rebind_evidence(directory, summary, evidence)
    elif fault == "nested_payload":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        bound = evidence["holdout_evidence"]["INDIA"]["BREAKOUT"]
        bound["evidence"] = _canonical({
            "hypothesis": "BREAKOUT",
            "market": "USA",
            "schema": "hope.research.synthetic-hypothesis-evidence.v1",
        })
        bound["sha256"] = hashlib.sha256(bound["evidence"].encode()).hexdigest()
        _rebind_evidence(directory, summary, evidence)
    elif fault == "regime_authority":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        bound = evidence["regime_evidence"]["INDIA"]
        receipt = json.loads(bound["receipt"])
        receipt["live_enabled"] = False
        bound["receipt"] = _canonical(receipt)
        bound["sha256"] = hashlib.sha256(bound["receipt"].encode()).hexdigest()
        _rebind_evidence(directory, summary, evidence)
    elif fault == "holdout_authority":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        bound = evidence["holdout_evidence"]["INDIA"]["RSI2_REVERSAL"]
        receipt = json.loads(bound["evidence"])
        receipt["operational_paper"] = False
        bound["evidence"] = _canonical(receipt)
        bound["sha256"] = hashlib.sha256(bound["evidence"].encode()).hexdigest()
        _rebind_evidence(directory, summary, evidence)
    elif fault == "ranking_authority":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        bound = evidence["ranking_evidence"]["USA"]["SIDEWAYS"]
        receipt = json.loads(bound["receipt"])
        receipt["operational_paper"] = False
        bound["receipt"] = _canonical(receipt)
        bound["sha256"] = hashlib.sha256(bound["receipt"].encode()).hexdigest()
        _rebind_evidence(directory, summary, evidence)
    elif fault == "scenario_semantic":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        name = "SYNTHETIC_LAB_INDIA_FILLED.json"
        receipt = json.loads(evidence["receipts"][name])
        receipt["technical_indicators"]["rsi"] = "51"
        evidence["receipts"][name] = _canonical(receipt) + "\n"
        manifest = json.loads(evidence["manifest"])
        manifest["receipts"][name] = hashlib.sha256(
            evidence["receipts"][name].encode()
        ).hexdigest()
        evidence["manifest"] = _canonical(manifest)
        _rebind_evidence(directory, summary, evidence)
    elif fault in {
        "metrics_semantic", "metrics_authority", "result_fingerprint",
        "result_provenance",
    }:
        metrics = json.loads((directory / "metrics.json").read_bytes())
        observed = metrics["cases"]["SYNTHETIC_LAB_USA_NO_TRADE.json"]
        if fault == "metrics_semantic":
            observed["simulated_outcome"] = "FILLED"
        elif fault == "result_fingerprint":
            observed["canonical_result"]["backtest"]["result"]["metrics"][
                "total_return"
            ] = "0.01"
            _, observed["result_fingerprint"] = research_result_fingerprint(
                observed["canonical_result"]
            )
        elif fault == "result_provenance":
            observed["canonical_result"]["research_provenance"][
                "environment"
            ] = "PAPER"
            _, observed["result_fingerprint"] = research_result_fingerprint(
                observed["canonical_result"]
            )
        else:
            observed["operational_paper"] = False
        raw = _write(directory / "metrics.json", metrics)
        summary["metrics_sha256"] = hashlib.sha256(raw).hexdigest()
        _write(directory / "qualification.json", summary)
    else:
        _write(directory / "unexpected.json", {})
    with pytest.raises(ValueError):
        verify(
            directory,
            source_commit=SOURCE,
            tested_commit=TESTED,
            postgres_major=16,
        )
