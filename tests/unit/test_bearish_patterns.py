from dataclasses import replace
from datetime import timedelta

import pytest

from hope.application.experiments.bearish_patterns import BearishPatternPlan, evaluate_bearish_patterns
from hope.domain.market_data.context import build_pit_market_context
from hope.domain.strategy_family import ResearchMarket, ResearchRegime
from test_regime_hypotheses import CONFIG, D, MINUTE, NOW, bars_for, decision, holdout_instruments


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize(("prices", "momentum", "breakdown"), [
    ((100, 97, 96), True, False),
    ((100, 103, 95), False, True),
    ((100, 97, 93), True, True),
    ((100, 97, 99), False, False),
])
def test_bearish_pattern_evidence_is_market_scoped_and_point_in_time(market, prices, momentum, breakdown):
    instrument, _ = holdout_instruments(market)
    plan = BearishPatternPlan(market, instrument, CONFIG, D(".03"), MINUTE)
    regime = decision(market, ResearchRegime.BEAR_TREND)
    bars = bars_for(instrument, (*prices, 1))

    def evaluate(observed=bars, evidence=regime, digest=plan.digest):
        context = build_pit_market_context(observed, NOW + 2 * MINUTE)
        return evaluate_bearish_patterns(plan, context, evidence, expected_plan_sha256=digest)

    result = evaluate()
    assert (result.downside_momentum, result.breakdown) == (momentum, breakdown)
    assert result.reason == ("SYNTHETIC_PATTERN_MATCH" if momentum or breakdown else "NO_TRADE")
    assert result.input_sha256 and evaluate(bars[:-1]) == result
    withheld = bars[2].model_copy(update={"effective_time": NOW + 3 * MINUTE})
    assert evaluate((*bars[:2], withheld, bars[3])).reason == "HYPOTHESIS_INSUFFICIENT_OBSERVATIONS"
    assert evaluate(evidence=replace(regime, regime=None)).reason == "REGIME_UNKNOWN"
    other_market = next(item for item in ResearchMarket if item is not market)
    assert evaluate(evidence=replace(regime, market=other_market)).reason == "REGIME_MARKET_MISMATCH"
    assert evaluate(evidence=replace(regime, regime=ResearchRegime.RECOVERY)).reason == "HYPOTHESIS_REGIME_INELIGIBLE"
    assert evaluate(digest="9" * 64).reason == "HYPOTHESIS_PREDECLARATION_MISMATCH"


def test_invalid_bearish_pattern_threshold_fails_closed():
    instrument, _ = holdout_instruments(ResearchMarket.INDIA)
    with pytest.raises(ValueError, match="BEARISH_PATTERN_PLAN_INVALID"):
        BearishPatternPlan(ResearchMarket.INDIA, instrument, CONFIG, D(0), timedelta(minutes=1))


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize("case", ["round_trip", "ineligible_regime", "expired_locate"])
def test_bearish_evidence_drives_borrow_bound_synthetic_short(market, case):
    from uuid import NAMESPACE_URL, uuid5

    from hope.application.backtests.engine import DeterministicBacktest
    from hope.application.backtests.short_research import SyntheticBorrowTerms
    from hope.application.backtests.synthetic_short_study import run_synthetic_short_study
    from hope.application.market_data.calendar import MarketSessionCalendar
    from hope.domain.execution.simulator import CostModel
    from hope.domain.risk.models import RiskAssessment, RiskDecision
    from hope.domain.signal.models import Signal, SignalType

    instrument, _ = holdout_instruments(market)
    entry = NOW + 2 * MINUTE
    cover = entry + MINUTE
    plan = BearishPatternPlan(market, instrument, CONFIG, D(".03"), MINUTE)
    regime = decision(market, ResearchRegime.BEAR_TREND if case != "ineligible_regime" else ResearchRegime.RECOVERY)
    locate_end = cover if case == "expired_locate" else cover + 2 * MINUTE
    locate = SyntheticBorrowTerms(market, instrument, NOW, locate_end,
                                  D(10), D(".365"), D(".5"), D(".3"))
    entry_digest = None

    def strategy(context):
        nonlocal entry_digest
        if context.as_of == entry:
            evidence = evaluate_bearish_patterns(plan, context, regime, expected_plan_sha256=plan.digest)
            if evidence.breakdown:
                entry_digest = evidence.input_sha256
            kind = SignalType.ENTRY
        elif context.as_of == cover:
            kind = SignalType.EXIT
        else:
            return None
        if entry_digest is None:
            return None
        return Signal(signal_id=uuid5(NAMESPACE_URL, f"synthetic-short:{kind}:{entry_digest}"),
                      instrument_id=instrument, strategy_version="TEST_BEARISH_PATTERN",
                      decision_time=context.as_of, signal_type=kind, conviction=D(".5"),
                      inputs_hash=entry_digest)

    def risk(signal):
        return RiskAssessment(signal_id=signal.signal_id, decision=RiskDecision.APPROVE,
                              reason_code="SYNTHETIC_TEST_RISK", approved_quantity=D(2))

    def run():
        return run_synthetic_short_study(
            DeterministicBacktest(D(2000), CostModel("synthetic", commission_rate=D(".01"))),
            bars_for(instrument, (100, 103, 95, 94, 90)), strategy, risk, market=market,
            borrow_terms=(locate,), session_calendar=MarketSessionCalendar(((NOW, NOW + 5 * MINUTE),)),
            expected_interval=MINUTE,
        )

    if case == "expired_locate":
        with pytest.raises(ValueError, match="BORROW_LOCATE_UNAVAILABLE"):
            run()
    elif case == "ineligible_regime":
        result = run()
        assert not result.simulation.events
        assert result.adjusted_final_state.cash == D(2000)
    else:
        result = run()
        sell, buy = result.simulation.events
        assert (sell.order_action.value, buy.order_action.value) == ("SELL_SHORT", "BUY_TO_COVER")
        assert result.adjusted_final_state.positions[instrument].quantity == 0
        assert result.observations[-1].cumulative_borrow_cost > 0
        assert result.adjusted_final_state.cash < result.simulation.final_state.cash
        assert result.observations[-1].net_exposure == 0
