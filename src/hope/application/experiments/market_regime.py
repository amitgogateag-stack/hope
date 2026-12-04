"""Research classification over a certified, completed market session panel."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import pairwise

from hope.application.experiments.config_hash import configuration_hash
from hope.domain.market_data.models import MarketBar
from hope.domain.strategy_family import ResearchMarket, ResearchRegime

SCHEMA = "hope.research.market-regime.v1"
ZERO = Decimal(0)
ONE = Decimal(1)


@dataclass(frozen=True, slots=True)
class RegimeConfig:
    fast_sessions: int
    slow_sessions: int
    persistence_sessions: int
    max_age_seconds: int
    trend_return: Decimal
    breadth_fraction: Decimal
    recovery_drawdown: Decimal
    sideways_range: Decimal
    volatility_ceiling: Decimal
    volume_ratio_floor: Decimal
    sideways_range_ratio_ceiling: Decimal

    def __post_init__(self) -> None:
        periods = (self.fast_sessions, self.slow_sessions, self.persistence_sessions, self.max_age_seconds)
        if any(type(value) is not int or value < 1 for value in periods):
            raise ValueError("REGIME_INVALID_PERIOD")
        if not 2 <= self.fast_sessions < self.slow_sessions:
            raise ValueError("REGIME_INVALID_AVERAGES")
        for value in (self.trend_return, self.recovery_drawdown, self.sideways_range):
            if not isinstance(value, Decimal) or not value.is_finite() or not ZERO < value < ONE:
                raise ValueError("REGIME_INVALID_THRESHOLD")
        if (not isinstance(self.breadth_fraction, Decimal) or not self.breadth_fraction.is_finite()
                or not Decimal("0.5") < self.breadth_fraction <= ONE):
            raise ValueError("REGIME_INVALID_BREADTH")
        for value in (self.volatility_ceiling, self.volume_ratio_floor, self.sideways_range_ratio_ceiling):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= ZERO:
                raise ValueError("REGIME_INVALID_PARTICIPATION_OR_VOLATILITY_LIMIT")

    @property
    def digest(self) -> str:
        fields = {name: str(value) if isinstance(value, Decimal) else value
                  for name, value in asdict(self).items()}
        return configuration_hash({"schema": SCHEMA, "parameters": fields})

    @property
    def required_sessions(self) -> int:
        return self.slow_sessions + self.persistence_sessions


@dataclass(frozen=True, slots=True)
class RegimePanel:
    market: ResearchMarket
    benchmark: str
    members: tuple[str, ...]
    completed_session_ends: tuple[datetime, ...]
    manifest_sha256: str
    bars: tuple[MarketBar, ...]
    scope_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class RegimeFeatures:
    momentum: Decimal
    fast_minus_slow: Decimal
    slow_slope: Decimal
    realized_volatility: Decimal
    rising_breadth: Decimal
    falling_breadth: Decimal
    drawdown: Decimal
    prior_drawdown: Decimal
    range_fraction: Decimal
    range_ratio: Decimal | None
    volume_ratio: Decimal | None


@dataclass(frozen=True, slots=True)
class RegimeDecision:
    market: ResearchMarket
    as_of: datetime
    config_sha256: str
    input_sha256: str | None
    regime: ResearchRegime | None
    reason: str
    features: RegimeFeatures | None
    latest_session_end: datetime | None = None
    fresh_until: datetime | None = None

    @property
    def label(self) -> str:
        return self.regime.value if self.regime is not None else "UNKNOWN"

    @property
    def disposition(self) -> str:
        return "RESEARCH_ONLY" if self.regime is not None else "NO_TRADE"


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("REGIME_REQUIRES_AWARE_TIME")
    return value.astimezone(UTC)


def _mean(values: tuple[Decimal, ...]) -> Decimal:
    return sum(values, ZERO) / len(values)


def _features(benchmark: tuple[MarketBar, ...], members: tuple[tuple[MarketBar, ...], ...],
              config: RegimeConfig) -> RegimeFeatures:
    closes = tuple(bar.close for bar in benchmark)
    current = closes[-1]
    fast = config.fast_sessions
    returns = tuple(right / left - ONE for left, right in pairwise(closes))
    average_return = _mean(returns)
    variance = _mean(tuple((value - average_return) ** 2 for value in returns))
    ranges = tuple((bar.high - bar.low) / bar.close for bar in benchmark)
    prior_range = _mean(ranges[:-1])
    prior_volume = _mean(tuple(bar.volume for bar in benchmark[:-1]))
    return RegimeFeatures(
        momentum=current / closes[-fast - 1] - ONE,
        fast_minus_slow=_mean(closes[-fast:]) / _mean(closes[1:]) - ONE,
        slow_slope=_mean(closes[1:]) / _mean(closes[:-1]) - ONE,
        realized_volatility=variance.sqrt(),
        rising_breadth=Decimal(sum(row[-1].close > row[-fast - 1].close for row in members)) / len(members),
        falling_breadth=Decimal(sum(row[-1].close < row[-fast - 1].close for row in members)) / len(members),
        drawdown=ONE - current / max(closes),
        prior_drawdown=ONE - closes[-fast - 1] / max(closes[:-fast]),
        range_fraction=(max(bar.high for bar in benchmark[-fast:])
                        - min(bar.low for bar in benchmark[-fast:])) / current,
        range_ratio=ranges[-1] / prior_range if prior_range else (None if ranges[-1] else ONE),
        volume_ratio=benchmark[-1].volume / prior_volume if prior_volume else None,
    )


def _candidate(f: RegimeFeatures, c: RegimeConfig) -> ResearchRegime | None:
    if (f.realized_volatility > c.volatility_ceiling or f.volume_ratio is None
            or f.volume_ratio < c.volume_ratio_floor):
        return None
    rising = f.momentum >= c.trend_return and f.rising_breadth >= c.breadth_fraction
    falling = f.momentum <= -c.trend_return and f.falling_breadth >= c.breadth_fraction
    if rising and f.prior_drawdown >= c.recovery_drawdown and f.drawdown < f.prior_drawdown:
        return ResearchRegime.RECOVERY
    if rising and f.fast_minus_slow > ZERO and f.slow_slope > ZERO:
        return ResearchRegime.BULL_TREND
    if falling and f.fast_minus_slow < ZERO and f.slow_slope < ZERO:
        return ResearchRegime.BEAR_TREND
    if (abs(f.momentum) < c.trend_return and abs(f.fast_minus_slow) < c.trend_return
            and f.range_fraction <= c.sideways_range
            and f.range_ratio is not None and f.range_ratio <= c.sideways_range_ratio_ceiling
            and max(f.rising_breadth, f.falling_breadth) < c.breadth_fraction):
        return ResearchRegime.SIDEWAYS
    return None


def classify_regime(panel: RegimePanel, *, as_of: datetime, config: RegimeConfig) -> RegimeDecision:
    """Classify a panel supplied by a trusted PIT/authorization adapter.

    Session ends, membership and manifest identity must come from that adapter.
    This pure engine never opens a provider connection or grants permissions.
    """
    as_of = _utc(as_of)
    config_hash = config.digest

    def refuse(reason: str) -> RegimeDecision:
        return RegimeDecision(panel.market, as_of, config_hash, None, None, reason, None)

    if not isinstance(panel.market, ResearchMarket):
        raise ValueError("REGIME_INVALID_MARKET")
    instruments = (panel.benchmark, *sorted(panel.members))
    if (not panel.members or len(set(instruments)) != len(instruments)
            or any(not item or item != item.strip() for item in instruments)
            or not re.fullmatch(r"[a-f0-9]{64}", panel.manifest_sha256)):
        return refuse("INVALID_PANEL_IDENTITY")

    try:
        sessions = tuple(map(_utc, panel.completed_session_ends))
    except ValueError:
        return refuse("INVALID_SESSION_TIME")
    if len(sessions) != config.required_sessions:
        return refuse("INSUFFICIENT_SESSIONS" if len(sessions) < config.required_sessions else "INVALID_SESSION_WINDOW")
    if any(left >= right for left, right in pairwise(sessions)) or sessions[-1] > as_of:
        return refuse("INVALID_COMPLETED_SESSIONS")
    if as_of - sessions[-1] > timedelta(seconds=config.max_age_seconds):
        return refuse("STALE_SESSION")

    expected = {(instrument, session) for instrument in instruments for session in sessions}
    indexed: dict[tuple[str, datetime], MarketBar] = {}
    for bar in panel.bars:
        event = _utc(bar.event_time)
        key = (bar.instrument_id, event)
        if key not in expected or key in indexed:
            return refuse("INCONSISTENT_PANEL_COVERAGE")
        times = (bar.available_time, bar.effective_time, bar.ingestion_time)
        if any(value is not None and _utc(value) > as_of for value in times):
            return refuse("OBSERVATION_UNAVAILABLE_AT_DECISION")
        indexed[key] = bar
    if indexed.keys() != expected:
        return refuse("INCOMPLETE_PANEL_COVERAGE")

    ordered = tuple(tuple(indexed[instrument, session] for session in sessions) for instrument in instruments)
    input_hash = configuration_hash({
        "schema": SCHEMA, "market": panel.market.value, "benchmark": panel.benchmark,
        "as_of": as_of.isoformat(), "manifest_sha256": panel.manifest_sha256,
        "scope_sha256": panel.scope_sha256,
        "rows": [bar.model_dump(mode="json") for row in ordered for bar in row],
    })
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        features = tuple(
            _features(ordered[0][index:index + config.slow_sessions + 1],
                      tuple(row[index:index + config.slow_sessions + 1] for row in ordered[1:]),
                      config)
            for index in range(config.persistence_sessions)
        )
        candidates = tuple(_candidate(value, config) for value in features)
    regime = candidates[-1]
    if regime is None:
        reason = "AMBIGUOUS_FEATURES"
    elif any(candidate != regime for candidate in candidates):
        reason, regime = "TRANSITION_PENDING", None
    else:
        reason = "PERSISTENT_CLASSIFICATION"
    return RegimeDecision(
        panel.market, as_of, config_hash, input_hash, regime, reason, features[-1],
        sessions[-1], sessions[-1] + timedelta(seconds=config.max_age_seconds),
    )
