"""Paired synthetic holdouts with one predeclared entry-filter difference."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from hope.application.experiments.config_hash import configuration_hash
from hope.application.experiments.cost_stress import COST_STRESS_EVIDENCE_SCHEMA, CostStressStageEvaluator
from hope.application.experiments.regime_hypotheses import HypothesisPlan, ResearchHypothesis
from hope.application.experiments.synthetic_hypothesis_study import (
    HypothesisFold,
    HypothesisStudyPlan,
    SessionVolumeEntryFilter,
    run_synthetic_hypothesis_study,
)
from hope.application.experiments.walk_forward import WALK_FORWARD_EVIDENCE_SCHEMA, WalkForwardStageEvaluator
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.domain.execution.simulator import CostModel
from hope.domain.risk.models import RiskAssessment, RiskDecision
from hope.domain.strategy_family import ResearchMarket, ResearchRegime
from test_regime_hypotheses import CONFIG, D, MINUTE, NOW, bars_for, decision, holdout_instruments


def metrics(fold):
    return {"total_pnl": str(fold.net_pnl), "max_drawdown": str(fold.drawdown)}


def artifact(schema, key, rows):
    return {"schema": schema, key: rows, "result_fingerprint": configuration_hash(rows)}


def risk(signal):
    return RiskAssessment(signal_id=signal.signal_id, decision=RiskDecision.APPROVE,
                          reason_code="SYNTHETIC_TEST_RISK", approved_quantity=D(2))


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize(("hypothesis_kind", "regime", "threshold", "prices", "benchmark_prices"), [
    (ResearchHypothesis.BREAKOUT, ResearchRegime.BULL_TREND, ".02",
     (100, 103, 110, 115, 116, 117, 100, 120, 135, 140, 141, 130), ()),
    (ResearchHypothesis.DEFENSIVE_RELATIVE_STRENGTH, ResearchRegime.BEAR_TREND, ".03",
     (100, 103, 101, 105, 106, 107, 100, 120, 121, 125, 126, 118),
     (100, 99, 70, 69, 68, 67, 100, 99, 70, 69, 68, 67)),
    (ResearchHypothesis.RSI2_REVERSAL, ResearchRegime.SIDEWAYS, "20",
     (100, 103, 80, 85, 86, 87, 100, 120, 20, 25, 26, 24), ()),
    (ResearchHypothesis.RELATIVE_STRENGTH_RECOVERY, ResearchRegime.RECOVERY, ".02",
     (100, 103, 110, 115, 116, 117, 100, 120, 135, 140, 141, 130),
     (100, 99, 102, 103, 104, 105, 100, 99, 102, 103, 104, 105)),
])
def test_paired_volume_filter_walk_forward_and_cost_stress(
    market, hypothesis_kind, regime, threshold, prices, benchmark_prices,
):
    instrument, benchmark = holdout_instruments(market)
    hypothesis = HypothesisPlan(
        hypothesis_kind, market, instrument, benchmark if benchmark_prices else None,
        CONFIG, 3, 60, D(".5"), D(threshold), D(".5"),
    )
    folds = tuple(HypothesisFold(NOW + start * MINUTE, NOW + (start + 2) * MINUTE,
                                NOW + (start + 6) * MINUTE) for start in (0, 6))
    study = HypothesisStudyPlan(
        hypothesis, NOW, folds, D(2000), CostModel("base", D(".01"), D(100)),
        D(".1"), timedelta(0), MINUTE, MINUTE, 3, "c" * 64,
        MarketSessionCalendar(tuple((fold.warmup_start, fold.test_end) for fold in folds)),
    )
    bars = bars_for(instrument, prices) + bars_for(benchmark, benchmark_prices)
    policy = SessionVolumeEntryFilter(D(5), D(".05"))
    regimes = tuple(replace(decision(market, regime), as_of=fold.test_start,
                           latest_session_end=fold.test_start, fresh_until=fold.test_start + MINUTE)
                    for fold in folds)
    costs = (study.costs, CostModel("stressed", D(".02"), D(200)))

    def run(cost, volume_filter):
        plan = replace(study, costs=cost, volume_entry_filter=volume_filter)
        return run_synthetic_hypothesis_study(plan, bars, regimes, risk, expected_study_sha256=plan.digest)

    baseline, filtered = (tuple(run(cost, gate) for cost in costs) for gate in (None, policy))
    for control, variant in zip(baseline, filtered, strict=True):
        assert control.market is variant.market is market
        assert control.study_sha256 != variant.study_sha256
        assert [fold.completed_trades for fold in control.folds] == [1, 1]
        assert [fold.completed_trades for fold in variant.folds] == [1, 0]
        assert control.folds[0] == variant.folds[0]
        assert variant.folds[1].net_pnl == 0
        assert not control.sample_sufficient and not variant.sample_sufficient
        original, changed = (json.loads(item.evidence_json)["folds"] for item in (control, variant))
        assert [fold["bars_sha256"] for fold in original] == [fold["bars_sha256"] for fold in changed]
        assert changed[0]["trace"][0]["reason"] == "VOLUME_FILTER_MATCHED"
        rejected = changed[1]["trace"][0]
        assert rejected["reason"] == "VOLUME_FILTER_REJECTED"
        assert rejected["volume_features"]["latest_bar_close"] == folds[1].test_start.isoformat()
        assert rejected["volume_features"]["close"] == "120"

    windows = {str(i): {"train_start": fold.warmup_start.isoformat(),
                       "train_end": fold.test_start.isoformat(), "test_start": fold.test_start.isoformat(),
                       "test_end": fold.test_end.isoformat()} for i, fold in enumerate(folds)}

    def walk(result):
        rows = [{"fold_id": str(i), **windows[str(i)], "metrics": metrics(fold)}
                for i, fold in enumerate(result.folds)]
        return artifact(WALK_FORWARD_EVIDENCE_SCHEMA, "folds", rows)

    comparison = WalkForwardStageEvaluator().evaluate(
        stage_protocol={"fold_ids": list(windows), "fold_definitions": windows,
                        "metrics": ["total_pnl", "max_drawdown"]},
        control_evidence=walk(baseline[0]), variant_evidence=walk(filtered[0]),
    )
    assert D(comparison["folds"]["0"]["metrics"]["total_pnl"]["delta"]) == 0
    assert D(comparison["folds"]["1"]["metrics"]["total_pnl"]["delta"]) == -baseline[0].folds[1].net_pnl

    assumptions = {cost.version: {"commission_rate": str(cost.commission_rate),
                                  "slippage_bps": str(cost.slippage_bps)} for cost in costs}

    def stress(results):
        rows = [{"scenario_id": cost.version, "cost_assumptions": assumptions[cost.version],
                 "metrics": {"total_pnl": str(sum(fold.net_pnl for fold in result.folds))}}
                for cost, result in zip(costs, results, strict=True)]
        return artifact(COST_STRESS_EVIDENCE_SCHEMA, "scenarios", rows)

    stressed = CostStressStageEvaluator().evaluate(
        stage_protocol={"scenario_ids": list(assumptions), "scenario_definitions": assumptions,
                        "metrics": ["total_pnl"]},
        control_evidence=stress(baseline), variant_evidence=stress(filtered),
    )["scenarios"]
    assert D(stressed["stressed"]["metrics"]["total_pnl"]["variant"]) < D(
        stressed["base"]["metrics"]["total_pnl"]["variant"]
    )


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize("condition", ["complete", "late_availability", "late_effective", "new_session"])
def test_volume_filter_requires_current_session_evidence_at_entry(market, condition):
    instrument, _ = holdout_instruments(market)
    hypothesis = HypothesisPlan(ResearchHypothesis.BREAKOUT, market, instrument, None, CONFIG,
                                3, 60, D(".5"), D(".02"), D(".5"))
    entry = NOW + 3 * MINUTE
    end = NOW + 7 * MINUTE
    fold = HypothesisFold(NOW, entry, end)
    sessions = ((NOW, entry), (entry, end)) if condition == "new_session" else ((NOW, end),)
    study = HypothesisStudyPlan(
        hypothesis, NOW, (fold,), D(2000), CostModel("base", D(".01"), D(100)),
        D(".1"), timedelta(0), MINUTE, MINUTE, 3, "c" * 64, MarketSessionCalendar(sessions),
    )
    bars = bars_for(instrument, (100, 101, 102, 110, 115, 116, 117))
    late = entry + MINUTE
    if condition == "late_availability":
        bars = (bars[0].model_copy(update={"available_time": late, "ingestion_time": late}), *bars[1:])
    if condition == "late_effective":
        bars = (bars[0].model_copy(update={"effective_time": late}), *bars[1:])
    regime = replace(decision(market, ResearchRegime.BULL_TREND), as_of=entry,
                     latest_session_end=entry, fresh_until=entry + MINUTE)

    def run(plan, observations=bars):
        return run_synthetic_hypothesis_study(plan, observations, (regime,), risk,
                                              expected_study_sha256=plan.digest)

    baseline = run(study)
    filtered = replace(study, volume_entry_filter=SessionVolumeEntryFilter(D(5), D(".05")))
    result = run(filtered)
    assert baseline.folds[0].completed_trades == 1
    control_trace = json.loads(baseline.evidence_json)["folds"][0]
    variant_trace = json.loads(result.evidence_json)["folds"][0]
    assert control_trace["bars_sha256"] == variant_trace["bars_sha256"]
    entry_trace = variant_trace["trace"][0]
    if condition == "complete":
        assert result.folds[0] == baseline.folds[0]
        assert entry_trace["reason"] == "VOLUME_FILTER_MATCHED"
        features = entry_trace["volume_features"]
        assert features["close"] == "102"
        assert features["latest_bar_close"] == entry.isoformat()
        different_opening_bar = bars_for(instrument, (100, 101, 102, 112, 115, 116, 117))
        changed = json.loads(run(filtered, different_opening_bar).evidence_json)["folds"][0]
        assert changed["trace"][0]["volume_features"] == features
    else:
        assert result.folds[0].decisions == result.folds[0].fills == 0
        assert entry_trace["reason"] == "VOLUME_FILTER_UNAVAILABLE"
        assert entry_trace["volume_features"] is None
