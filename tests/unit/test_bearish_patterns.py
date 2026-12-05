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
