"""Predeclared strategy hypotheses for regime-conditioned research."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from enum import StrEnum
from itertools import pairwise
from re import fullmatch
from uuid import UUID, NAMESPACE_URL, uuid5

from hope.application.experiments.config_hash import configuration_hash
from hope.application.experiments.market_regime import RegimeDecision, _utc
from hope.application.experiments.regime_family_evaluation import regime_research_blocker
from hope.application.experiments.strategy_family_eligibility import bind_strategy_family_research
from hope.application.market_data.technical_indicators import TechnicalIndicatorConfig, calculate_technical_indicators
from hope.domain.market_data.context import PITMarketContext
from hope.domain.market_data.models import MarketBar
from hope.domain.signal.models import Signal, SignalType
from hope.domain.strategy_family import ResearchMarket, ResearchRegime


class ResearchHypothesis(StrEnum):
    BREAKOUT = "BREAKOUT"
    DEFENSIVE_RELATIVE_STRENGTH = "DEFENSIVE_RELATIVE_STRENGTH"
    RSI2_REVERSAL = "RSI2_REVERSAL"
    RELATIVE_STRENGTH_RECOVERY = "RELATIVE_STRENGTH_RECOVERY"


HYPOTHESES = {
    ResearchHypothesis.BREAKOUT: (ResearchRegime.BULL_TREND, "TIME_SERIES_TREND"),
    ResearchHypothesis.DEFENSIVE_RELATIVE_STRENGTH: (ResearchRegime.BEAR_TREND, "LOW_VOLATILITY_DEFENSIVE"),
    ResearchHypothesis.RSI2_REVERSAL: (ResearchRegime.SIDEWAYS, "SHORT_TERM_REVERSAL"),
    ResearchHypothesis.RELATIVE_STRENGTH_RECOVERY: (ResearchRegime.RECOVERY, "CROSS_SECTIONAL_MOMENTUM"),
}


@dataclass(frozen=True, slots=True)
class HypothesisPlan:
    hypothesis: ResearchHypothesis
    market: ResearchMarket
    instrument_id: UUID
    benchmark_id: UUID | None
    regime_config_sha256: str
    lookback_bars: int
    max_mark_age_seconds: int
    minimum_volume_ratio: Decimal
    threshold: Decimal
    simulated_conviction: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.hypothesis, ResearchHypothesis) or not isinstance(self.market, ResearchMarket):
            raise ValueError("RESEARCH_HYPOTHESIS_SCOPE_INVALID")
        if not isinstance(self.instrument_id, UUID) or self.instrument_id == self.benchmark_id:
            raise ValueError("RESEARCH_HYPOTHESIS_INSTRUMENT_INVALID")
        needs_benchmark = self.hypothesis in {
            ResearchHypothesis.DEFENSIVE_RELATIVE_STRENGTH, ResearchHypothesis.RELATIVE_STRENGTH_RECOVERY,
        }
        if (needs_benchmark and not isinstance(self.benchmark_id, UUID)) or (not needs_benchmark and self.benchmark_id is not None):
            raise ValueError("RESEARCH_HYPOTHESIS_BENCHMARK_INVALID")
        if type(self.lookback_bars) is not int or self.lookback_bars < 3 or type(self.max_mark_age_seconds) is not int or self.max_mark_age_seconds <= 0:
            raise ValueError("RESEARCH_HYPOTHESIS_WINDOW_INVALID")
        if not fullmatch(r"[a-f0-9]{64}", self.regime_config_sha256):
            raise ValueError("RESEARCH_HYPOTHESIS_REGIME_CONFIG_INVALID")
        for value in (self.minimum_volume_ratio, self.threshold, self.simulated_conviction):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError("RESEARCH_HYPOTHESIS_THRESHOLD_INVALID")
        limit = 100 if self.hypothesis is ResearchHypothesis.RSI2_REVERSAL else 1
        if not 0 < self.threshold < limit or self.simulated_conviction > 1:
            raise ValueError("RESEARCH_HYPOTHESIS_THRESHOLD_INVALID")

    @property
    def digest(self) -> str:
        return configuration_hash({
            "schema": "hope.research.regime-hypothesis.v1",
            "hypothesis": self.hypothesis.value, "market": self.market.value,
            "instrument_id": str(self.instrument_id),
            "benchmark_id": str(self.benchmark_id) if self.benchmark_id else None,
            "regime_config_sha256": self.regime_config_sha256, "lookback_bars": self.lookback_bars,
            "max_mark_age_seconds": self.max_mark_age_seconds,
            "minimum_volume_ratio": str(self.minimum_volume_ratio), "threshold": str(self.threshold),
            "simulated_conviction": str(self.simulated_conviction),
        })


@dataclass(frozen=True, slots=True)
class HypothesisObservation:
    market: ResearchMarket
    hypothesis: ResearchHypothesis
    at: datetime
    reason: str
    input_sha256: str | None
    score: Decimal | None
    backtest_signal: Signal | None


def evaluate_regime_hypothesis(
    plan: HypothesisPlan, context: PITMarketContext, regime: RegimeDecision, *, expected_plan_sha256: str,
) -> HypothesisObservation:
    """Evaluate one explicitly pinned research hypothesis over visible bars."""
    at = _utc(context.as_of)

    def abstain(reason: str) -> HypothesisObservation:
        return HypothesisObservation(plan.market, plan.hypothesis, at, reason, None, None, None)

    if plan.digest != expected_plan_sha256:
        return abstain("HYPOTHESIS_PREDECLARATION_MISMATCH")
    blocker = regime_research_blocker(regime, market=plan.market, at=at, expected_config_sha256=plan.regime_config_sha256)
    if blocker is not None:
        return abstain(blocker)
    expected_regime, family = HYPOTHESES[plan.hypothesis]
    if regime.regime is not expected_regime:
        return abstain("HYPOTHESIS_REGIME_INELIGIBLE")
    bind_strategy_family_research(family=family, market=plan.market, regime=expected_regime)

    bars = context.for_instrument(str(plan.instrument_id))[-plan.lookback_bars:]
    benchmark = context.for_instrument(str(plan.benchmark_id))[-plan.lookback_bars:] if plan.benchmark_id else ()
    if len(bars) != plan.lookback_bars or (plan.benchmark_id is not None and len(benchmark) != len(bars)):
        return abstain("HYPOTHESIS_INSUFFICIENT_OBSERVATIONS")
    clocks = tuple(_utc(bar.event_time) for bar in bars)
    if clocks != tuple(sorted(set(clocks))) or (benchmark and clocks != tuple(_utc(bar.event_time) for bar in benchmark)):
        return abstain("HYPOTHESIS_WINDOW_MISMATCH")
    if at - clocks[-1] > timedelta(seconds=plan.max_mark_age_seconds):
        return abstain("HYPOTHESIS_STALE_MARK")
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        average_volume = sum((bar.volume for bar in bars[:-1]), Decimal(0)) / (len(bars) - 1)
        if average_volume <= 0 or bars[-1].volume <= 0 or bars[-1].volume / average_volume < plan.minimum_volume_ratio:
            return abstain("HYPOTHESIS_LIQUIDITY_INSUFFICIENT")
        try:
            score, matched = _score(plan, bars, benchmark)
        except ValueError:
            return abstain("HYPOTHESIS_INDICATOR_INPUT_INCONSISTENT")

    input_sha256 = configuration_hash({
        "plan_sha256": plan.digest, "regime_input_sha256": regime.input_sha256, "at": at.isoformat(),
        "bars": [bar.model_dump(mode="json") for bar in (*bars, *benchmark)],
    })
    signal = None
    if matched:
        signal = Signal(
            signal_id=uuid5(NAMESPACE_URL, f"hope:synthetic-hypothesis:{input_sha256}"),
            instrument_id=plan.instrument_id, strategy_version=f"RESEARCH_{plan.hypothesis.value}_V1",
            decision_time=at, signal_type=SignalType.ENTRY, conviction=plan.simulated_conviction, inputs_hash=input_sha256,
        )
    return HypothesisObservation(
        plan.market, plan.hypothesis, at, "SYNTHETIC_HYPOTHESIS_MATCH" if signal else "NO_TRADE",
        input_sha256, score, signal,
    )


def _score(plan: HypothesisPlan, bars: tuple[MarketBar, ...], benchmark: tuple[MarketBar, ...]) -> tuple[Decimal, bool]:
    if plan.hypothesis is ResearchHypothesis.BREAKOUT:
        score = bars[-1].close / max(bar.high for bar in bars[:-1]) - 1
        return score, score >= plan.threshold
    if plan.hypothesis is ResearchHypothesis.RSI2_REVERSAL:
        rsi = calculate_technical_indicators(bars, config=TechnicalIndicatorConfig(rsi_period=2))[-1].rsi
        if rsi is None:
            raise ValueError("RESEARCH_HYPOTHESIS_RSI_UNAVAILABLE")
        return rsi, rsi <= plan.threshold
    own_return = bars[-1].close / bars[0].close - 1
    score = own_return - (benchmark[-1].close / benchmark[0].close - 1)
    if plan.hypothesis is ResearchHypothesis.DEFENSIVE_RELATIVE_STRENGTH:
        return score, score >= plan.threshold and _variance(bars) < _variance(benchmark)
    return score, score >= plan.threshold and own_return > 0


def _variance(bars: tuple[MarketBar, ...]) -> Decimal:
    changes = tuple(right.close / left.close - 1 for left, right in pairwise(bars))
    average = sum(changes, Decimal(0)) / len(changes)
    return sum(((change - average) ** 2 for change in changes), Decimal(0)) / len(changes)
