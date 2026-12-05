"""Point-in-time evidence for synthetic bearish research."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from re import fullmatch
from uuid import UUID

from hope.application.experiments.config_hash import configuration_hash
from hope.application.experiments.market_regime import RegimeDecision, _utc
from hope.application.experiments.regime_family_evaluation import regime_research_blocker
from hope.domain.market_data.context import PITMarketContext
from hope.domain.strategy_family import ResearchMarket, ResearchRegime


@dataclass(frozen=True, slots=True)
class BearishPatternPlan:
    market: ResearchMarket
    instrument_id: UUID
    regime_config_sha256: str
    minimum_decline: Decimal
    maximum_mark_age: timedelta

    def __post_init__(self) -> None:
        if (not self.minimum_decline.is_finite() or not 0 < self.minimum_decline < 1
                or self.maximum_mark_age <= timedelta(0)
                or not fullmatch(r"[a-f0-9]{64}", self.regime_config_sha256)):
            raise ValueError("BEARISH_PATTERN_PLAN_INVALID")

    @property
    def digest(self) -> str:
        return configuration_hash({
            "schema": "hope.research.bearish-pattern.v1",
            "market": self.market.value,
            "instrument": str(self.instrument_id),
            "regime_config_sha256": self.regime_config_sha256,
            "minimum_decline": str(self.minimum_decline),
            "maximum_mark_age": str(self.maximum_mark_age),
        })


@dataclass(frozen=True, slots=True)
class BearishPatternEvidence:
    reason: str
    downside_momentum: bool = False
    breakdown: bool = False
    input_sha256: str | None = None


def evaluate_bearish_patterns(
    plan: BearishPatternPlan,
    context: PITMarketContext,
    regime: RegimeDecision,
    *,
    expected_plan_sha256: str,
) -> BearishPatternEvidence:
    """Evaluate the latest three visible bars without producing an order signal."""
    if plan.digest != expected_plan_sha256:
        return BearishPatternEvidence("HYPOTHESIS_PREDECLARATION_MISMATCH")
    at = _utc(context.as_of)
    blocker = regime_research_blocker(
        regime, market=plan.market, at=at, expected_config_sha256=plan.regime_config_sha256,
    )
    if blocker is not None:
        return BearishPatternEvidence(blocker)
    if regime.regime is not ResearchRegime.BEAR_TREND:
        return BearishPatternEvidence("HYPOTHESIS_REGIME_INELIGIBLE")

    bars = context.for_instrument(str(plan.instrument_id))[-3:]
    if len(bars) != 3:
        return BearishPatternEvidence("HYPOTHESIS_INSUFFICIENT_OBSERVATIONS")
    clocks = tuple(_utc(bar.event_time) for bar in bars)
    if not clocks[0] < clocks[1] < clocks[2]:
        return BearishPatternEvidence("HYPOTHESIS_WINDOW_MISMATCH")
    if (at - clocks[-1] > plan.maximum_mark_age
            or max(clocks[1] - clocks[0], clocks[2] - clocks[1]) > plan.maximum_mark_age):
        return BearishPatternEvidence("HYPOTHESIS_STALE_MARK")

    first, middle, last = bars
    ratio = 1 - Fraction(plan.minimum_decline)
    momentum = first.close > middle.close > last.close and Fraction(last.close) <= Fraction(first.close) * ratio
    breakdown = Fraction(last.close) <= Fraction(min(first.low, middle.low)) * ratio
    digest = configuration_hash({
        "plan_sha256": plan.digest,
        "regime_input_sha256": regime.input_sha256,
        "decision_at": at.isoformat(),
        "bars": [bar.model_dump(mode="json") for bar in bars],
    })
    return BearishPatternEvidence("SYNTHETIC_PATTERN_MATCH" if momentum or breakdown else "NO_TRADE",
                                 momentum, breakdown, digest)
