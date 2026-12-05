import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from hope.application.backtests.engine import DeterministicBacktest
from hope.application.experiments.market_regime import RegimeDecision
from hope.application.experiments.regime_hypotheses import (
    HypothesisPlan,
    ResearchHypothesis,
    evaluate_regime_hypothesis,
)
from hope.application.experiments.ranking_publication import (
    ranking_publication_receipt,
    verify_ranking_publication_receipt,
)
from hope.application.experiments.strategy_ranking import (
    RegimeRankingPolicy,
    rank_hypothesis_studies,
)
from hope.domain.execution.models import OrderSide
from hope.domain.execution.simulator import CostModel
from hope.domain.market_data.context import build_pit_market_context
from hope.domain.market_data.models import MarketBar
from hope.domain.risk.models import RiskAssessment, RiskDecision
from hope.domain.strategy_family import RESEARCH_CURRENCIES, ResearchMarket, ResearchRegime

D = Decimal
NOW = datetime(2026, 12, 4, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
CONFIG = "a" * 64
INSTRUMENT, BENCHMARK = (
    uuid5(NAMESPACE_URL, f"hope:synthetic-holdout:{role}") for role in ("instrument", "benchmark")
)


def holdout_instruments(market):
    return tuple(
        uuid5(NAMESPACE_URL, f"hope:synthetic-holdout:{market.value}:{role}")
        for role in ("instrument", "benchmark")
    )


def bars_for(token, prices, *, latest_volume=1000, start=NOW):
    return tuple(
        MarketBar(instrument_id=str(token), event_time=start + index * MINUTE,
                  available_time=start + index * MINUTE, ingestion_time=start + index * MINUTE,
                  open=price, high=price, low=price, close=price,
                  volume=latest_volume if index == len(prices) - 1 else 1000)
        for index, price in enumerate(prices)
    )


def decision(market, regime):
    at = NOW + 2 * MINUTE
    return RegimeDecision(market, at, CONFIG, "b" * 64, regime, "PERSISTENT_CLASSIFICATION",
                          None, at, at + MINUTE)


def preserve_holdout(market, hypothesis, result):
    if output := os.getenv("HOPE_SYNTHETIC_HOLDOUT_RECEIPT_DIR"):
        path = Path(output) / f"SYNTHETIC_HOLDOUT_{market.value}_{hypothesis.value}.json"
        path.write_text(json.dumps({
            "source_commit": os.environ["HOPE_SOURCE_COMMIT"],
            "tested_commit": os.environ["HOPE_TESTED_COMMIT"],
            "evidence": result.evidence_json,
            "sha256": result.evidence_sha256,
        }, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")


HYPOTHESIS_CASES = [
    (ResearchHypothesis.BREAKOUT, ResearchRegime.BULL_TREND, (100, 103, 110), (), ".02"),
    (ResearchHypothesis.DEFENSIVE_RELATIVE_STRENGTH, ResearchRegime.BEAR_TREND,
     (100, 99, 98), (100, 89, 80), ".03"),
    (ResearchHypothesis.RSI2_REVERSAL, ResearchRegime.SIDEWAYS, (100, 99, 98), (), "20"),
    (ResearchHypothesis.RELATIVE_STRENGTH_RECOVERY, ResearchRegime.RECOVERY,
     (93, 97, 102), (93, 94, 95), ".02"),
]


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize(("hypothesis", "regime", "prices", "benchmark", "threshold"), HYPOTHESIS_CASES)
def test_predeclared_hypotheses_bind_only_visible_market_evidence(market, hypothesis, regime, prices, benchmark, threshold):
    plan = HypothesisPlan(hypothesis, market, INSTRUMENT, BENCHMARK if benchmark else None, CONFIG, 3, 60, D(".5"), D(threshold), D(".5"))
    at = NOW + 2 * MINUTE
    bars = (*bars_for(INSTRUMENT, prices), *bars_for(BENCHMARK, benchmark))
    context = build_pit_market_context(bars, at)
    market_regime = decision(market, regime)

    def evaluate(current=context, evidence=market_regime, expected=plan.digest):
        return evaluate_regime_hypothesis(plan, current, evidence, expected_plan_sha256=expected)

    matched = evaluate()
    assert matched.backtest_signal is not None
    assert matched.backtest_signal.inputs_hash == matched.input_sha256
    assert matched.backtest_signal.decision_time == at
    assert evaluate(build_pit_market_context(bars + (bars_for(INSTRUMENT, (*prices, 999))[-1],), at)) == matched
    assert evaluate(expected="9" * 64).backtest_signal is None
    assert evaluate(evidence=replace(market_regime, regime=None)).reason == "REGIME_UNKNOWN"
    other_market = next(item for item in ResearchMarket if item is not market)
    assert evaluate(evidence=replace(market_regime, market=other_market)).reason == "REGIME_MARKET_MISMATCH"
    low_volume = (*bars_for(INSTRUMENT, prices, latest_volume=1), *bars_for(BENCHMARK, benchmark))
    assert evaluate(build_pit_market_context(low_volume, at)).reason == "HYPOTHESIS_LIQUIDITY_INSUFFICIENT"


def test_research_breakout_uses_existing_cost_liquidity_and_no_trade_backtest_paths():
    market = ResearchMarket.USA
    regime = decision(market, ResearchRegime.BULL_TREND)
    plan = HypothesisPlan(ResearchHypothesis.BREAKOUT, market, INSTRUMENT, None, CONFIG, 3, 60, D(".5"), D(".02"), D(".5"))

    def strategy(context):
        if context.as_of == regime.as_of:
            return evaluate_regime_hypothesis(plan, context, regime, expected_plan_sha256=plan.digest).backtest_signal
        return None

    def risk(signal):
        return RiskAssessment(signal_id=signal.signal_id, decision=RiskDecision.APPROVE,
                              reason_code="SYNTHETIC_TEST_RISK", approved_quantity=D(8))

    test = DeterministicBacktest(D(2000), CostModel("synthetic-v1", D(".01"), D(100)),
                                 max_volume_participation=D(".01"))
    result = test.run(bars_for(INSTRUMENT, (100, 103, 110, 115), latest_volume=300), strategy, risk, OrderSide.BUY)
    assert len(result.events) == 1
    fill = result.events[0].result.fill
    assert fill is not None and (fill.quantity, fill.price, fill.commission) == (3, D("116.15"), D("3.4845"))
    assert result.unfilled_order_ids
    assert result.metrics.total_pnl < 0

    result = test.run(bars_for(INSTRUMENT, (100, 103, 103, 115)), strategy, risk, OrderSide.BUY)
    assert not result.decisions and not result.events
    assert result.metrics.total_pnl == 0


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize(("hypothesis", "regime", "prices", "benchmark", "threshold"), HYPOTHESIS_CASES)
def test_each_regime_hypothesis_runs_a_complete_costed_holdout(market, hypothesis, regime, prices, benchmark, threshold):
    from hope.application.experiments.synthetic_hypothesis_study import (
        HypothesisFold, HypothesisStudyPlan, run_synthetic_hypothesis_study,
    )
    from hope.application.market_data.calendar import MarketSessionCalendar

    instrument_id, benchmark_id = holdout_instruments(market)
    hypothesis_plan = HypothesisPlan(
        hypothesis, market, instrument_id, benchmark_id if benchmark else None, CONFIG, 3, 60,
        D(".5"), D(threshold), D(".5"),
    )
    fold = HypothesisFold(NOW, NOW + MINUTE * 2, NOW + MINUTE * 6)
    study = HypothesisStudyPlan(
        hypothesis_plan, NOW, (fold,), D(2000), CostModel("costs", D(".01"), D(100)),
        D(".1"), timedelta(0), MINUTE, MINUTE, 2, "c" * 64,
        MarketSessionCalendar(((fold.warmup_start, fold.test_end),)),
    )
    traded = bars_for(instrument_id, (*prices, prices[-1], prices[-1], prices[-1] + 1))
    comparison = bars_for(benchmark_id, (*benchmark, *([benchmark[-1]] * 3))) if benchmark else ()
    evidence = decision(market, regime)

    def risk(signal):
        return RiskAssessment(signal_id=signal.signal_id, decision=RiskDecision.APPROVE,
                              reason_code="SYNTHETIC_TEST_RISK", approved_quantity=D(2))

    def run(classification):
        return run_synthetic_hypothesis_study(study, traded + comparison, (classification,), risk,
                                             expected_study_sha256=study.digest)

    matched = run(evidence)
    executed, = matched.folds
    assert (executed.decisions, executed.fills, executed.completed_trades, executed.open_quantity) == (2, 2, 1, 0)
    assert executed.net_pnl == executed.gross_pnl - executed.commissions
    assert executed.commissions > 0 and executed.executed_slippage > 0
    assert matched.sample_sufficient is False
    blocked, = run(replace(evidence, regime=None)).folds
    assert (blocked.fills, blocked.net_pnl, blocked.executed_slippage) == (0, 0, 0)
    if hypothesis is not ResearchHypothesis.BREAKOUT:
        preserve_holdout(market, hypothesis, matched)


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize(("hypothesis", "regime", "prices", "benchmark", "threshold"), HYPOTHESIS_CASES)
def test_publish_complete_costed_regime_ranking_receipt(
    market, hypothesis, regime, prices, benchmark, threshold,
):
    from hope.application.experiments.synthetic_hypothesis_study import (
        HypothesisFold, HypothesisStudyPlan, run_synthetic_hypothesis_study,
    )
    from hope.application.market_data.calendar import MarketSessionCalendar

    instrument_id, benchmark_id = holdout_instruments(market)
    starts = (NOW, NOW + 10 * MINUTE)
    folds = tuple(HypothesisFold(start, start + 2 * MINUTE, start + 6 * MINUTE) for start in starts)
    traded = tuple(
        bar for start in starts
        for bar in bars_for(instrument_id, (*prices, prices[-1], prices[-1], prices[-1] + 1), start=start)
    )
    comparison = tuple(
        bar for start in starts
        for bar in (
            bars_for(benchmark_id, (*benchmark, *([benchmark[-1]] * 3)), start=start)
            if benchmark else ()
        )
    )
    classifications = tuple(
        classification
        for fold in folds
        for classification in (
            replace(
                decision(market, regime), as_of=fold.test_start,
                latest_session_end=fold.test_start, fresh_until=fold.test_start + MINUTE,
            ),
            replace(
                decision(market, regime), as_of=fold.test_end - MINUTE, regime=None,
                latest_session_end=fold.test_end - MINUTE, fresh_until=fold.test_end,
            ),
        )
    )

    def risk(signal):
        return RiskAssessment(
            signal_id=signal.signal_id, decision=RiskDecision.APPROVE,
            reason_code="SYNTHETIC_TEST_RISK", approved_quantity=D(2),
        )

    studies = []
    for candidate_threshold in (D(threshold), D(threshold) / 2):
        hypothesis_plan = HypothesisPlan(
            hypothesis, market, instrument_id, benchmark_id if benchmark else None,
            CONFIG, 3, 60, D(".5"), candidate_threshold, D(".5"),
        )
        study = HypothesisStudyPlan(
            hypothesis_plan, NOW - MINUTE, folds, D(2000),
            CostModel("costs", D(".01"), D(100)), D(".1"), timedelta(0),
            MINUTE, MINUTE, 2, "c" * 64,
            MarketSessionCalendar(tuple((fold.warmup_start, fold.test_end) for fold in folds)),
        )
        studies.append(run_synthetic_hypothesis_study(
            study, traded + comparison, classifications, risk,
            expected_study_sha256=study.digest,
        ))
    candidates = tuple(studies)
    assert all(item.sample_sufficient for item in candidates)
    assert all(sum(fold.completed_trades for fold in item.folds) == 2 for item in candidates)
    policy = RegimeRankingPolicy(
        market, regime, RESEARCH_CURRENCIES[market],
        tuple(sorted(item.study_sha256 for item in candidates)), 2, 2,
    )
    result = rank_hypothesis_studies(
        policy, candidates, expected_policy_sha256=policy.digest,
    )
    source = os.getenv("HOPE_SOURCE_COMMIT", "1" * 40)
    tested = os.getenv("HOPE_TESTED_COMMIT", "2" * 40)
    receipt = ranking_publication_receipt(
        policy, result, candidates, source_commit=source, tested_commit=tested,
    )
    assert verify_ranking_publication_receipt(
        receipt, source_commit=source, tested_commit=tested,
    ) == json.loads(result.evidence_json)
    if output := os.getenv("HOPE_SYNTHETIC_RANKING_RECEIPT_DIR"):
        path = Path(output) / f"SYNTHETIC_RANKING_{market.value}_{regime.value}.json"
        path.write_text(receipt, encoding="utf-8", newline="\n")

@pytest.mark.parametrize("market", list(ResearchMarket))
def test_costed_holdout_folds_reconcile_and_report_insufficient_samples(market):
    from hope.application.experiments.synthetic_hypothesis_study import (
        HypothesisFold, HypothesisStudyPlan, run_synthetic_hypothesis_study,
    )
    from hope.application.market_data.calendar import MarketSessionCalendar

    instrument_id, _ = holdout_instruments(market)
    plan = HypothesisPlan(ResearchHypothesis.BREAKOUT, market, instrument_id, None, CONFIG, 3,
                          60, D(".5"), D(".02"), D(".5"))
    folds = tuple(HypothesisFold(NOW + MINUTE * start, NOW + MINUTE * (start + 2), NOW + MINUTE * (start + 6))
                  for start in (0, 6))
    study = HypothesisStudyPlan(plan, NOW, folds, D(2000), CostModel("costs", D(".01"), D(100)),
                                D(".1"), timedelta(0), MINUTE, MINUTE, 3, "c" * 64,
                                MarketSessionCalendar(tuple((fold.warmup_start, fold.test_end) for fold in folds)))
    series = bars_for(instrument_id, (100, 103, 110, 115, 116, 117, 200, 201, 202, 205, 206, 210, 999))
    regimes = tuple(
        replace(decision(market, ResearchRegime.BULL_TREND), as_of=fold.test_start,
                latest_session_end=fold.test_start, fresh_until=fold.test_start + MINUTE)
        for fold in folds
    )

    def risk(signal):
        return RiskAssessment(signal_id=signal.signal_id, decision=RiskDecision.APPROVE,
                              reason_code="SYNTHETIC_TEST_RISK", approved_quantity=D(2))

    def run(selected=study, bars=series, evidence=regimes):
        return run_synthetic_hypothesis_study(selected, bars, evidence, risk, expected_study_sha256=selected.digest)

    result = run()
    assert result.market is market and result.study_sha256 == study.digest
    first, second = result.folds
    assert (first.decisions, first.fills, first.completed_trades, first.open_quantity) == (2, 2, 1, 0)
    assert first.gross_pnl - first.commissions == first.net_pnl
    assert first.peak_gross_exposure > 0
    assert first.matched_trade_lots == 1 and first.executed_slippage > 0
    assert first.gross_profit_factor == first.net_profit_factor == 0
    assert (second.decisions, second.fills, second.completed_trades, second.net_pnl) == (0, 0, 0, 0)
    assert second.matched_trade_lots == second.executed_slippage == 0
    assert second.gross_profit_factor is second.net_profit_factor is None
    winning = run(bars=bars_for(instrument_id, (100, 103, 110, 115, 116, 140, 200, 201, 202, 205, 206, 210, 999))).folds[0]
    assert winning.net_pnl > 0
    assert winning.gross_profit_factor is winning.net_profit_factor is None
    assert not result.sample_sufficient
    receipt = json.loads(result.evidence_json)
    assert sha256(result.evidence_json.encode()).hexdigest() == result.evidence_sha256
    assert (receipt["market"], receipt["hypothesis"], receipt["regime"]) == (market.value, "BREAKOUT", "BULL_TREND")
    assert receipt["study_sha256"] == study.digest and receipt["sample_sufficient"] is False
    assert receipt["folds"][0]["measurements"]["executed_slippage"] == str(first.executed_slippage)
    assert receipt["folds"][1]["measurements"]["net_profit_factor"] is None
    missing = run(evidence=())
    assert all(fold.fills == 0 and fold.missing_regime_decisions == 4 for fold in missing.folds)
    for fold in json.loads(missing.evidence_json)["folds"]:
        assert fold["measurements"]["missing_regime_decisions"] == "4"
        assert len(fold["trace"]) == 4
        assert all(row["reason"] == "REGIME_DECISION_UNAVAILABLE" and row["input_sha256"] is None
                   for row in fold["trace"])
    assert run(bars=series[:-1]) == result
    changed_bars = (*series[:11], series[11].model_copy(update={"volume": D(900)}), series[12])
    changed = run(bars=changed_bars)
    assert changed.folds == result.folds and changed.evidence_sha256 != result.evidence_sha256
    assert json.loads(changed.evidence_json)["folds"][1]["bars_sha256"] != receipt["folds"][1]["bars_sha256"]
    assert run(replace(study, minimum_completed_trades=1)).sample_sufficient
    with pytest.raises(ValueError, match="OVERLAPPING_HOLDOUTS"):
        replace(study, folds=(folds[0], replace(folds[1], test_start=NOW + MINUTE * 5, warmup_start=NOW + MINUTE * 3)))
    with pytest.raises(ValueError, match="REGIME_INVENTORY_INVALID"):
        run(evidence=(regimes[0], regimes[0]))
    with pytest.raises(ValueError, match="HOLDOUT_DATA_UNAVAILABLE"):
        run(bars=series[:5] + series[6:])
    with pytest.raises(ValueError, match="DUPLICATE_HOLDOUT_OBSERVATION"):
        run(bars=series[:5] + (series[4],) + series[5:])
    preserve_holdout(market, plan.hypothesis, result)
