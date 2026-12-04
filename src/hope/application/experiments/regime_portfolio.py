"""Read-only portfolio analysis conditioned on point-in-time research regimes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import combinations, pairwise
from re import fullmatch
from uuid import UUID

from hope.application.experiments.config_hash import configuration_hash
from hope.application.experiments.market_regime import RegimeDecision, _utc
from hope.application.experiments.regime_family_evaluation import regime_research_blocker
from hope.domain.market_data.context import PITMarketContext
from hope.domain.portfolio.ledger import PortfolioLedger
from hope.domain.portfolio.valuation import PortfolioValuation, value_portfolio
from hope.domain.strategy_family import RESEARCH_CURRENCIES, ResearchMarket, ResearchRegime

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class PortfolioResearchScope:
    market: ResearchMarket
    sectors: tuple[tuple[UUID, str], ...]
    max_mark_age_seconds: int
    max_volume_participation: Decimal
    regime_config_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.market, ResearchMarket):
            raise ValueError("PORTFOLIO_RESEARCH_MARKET_INVALID")
        if not fullmatch(r"[a-f0-9]{64}", self.regime_config_sha256):
            raise ValueError("PORTFOLIO_RESEARCH_REGIME_CONFIG_INVALID")
        if type(self.max_mark_age_seconds) is not int or self.max_mark_age_seconds <= 0:
            raise ValueError("PORTFOLIO_RESEARCH_MARK_AGE_INVALID")
        if (not isinstance(self.max_volume_participation, Decimal)
                or not self.max_volume_participation.is_finite()
                or not ZERO < self.max_volume_participation <= 1):
            raise ValueError("PORTFOLIO_RESEARCH_LIQUIDITY_POLICY_INVALID")
        if (len(dict(self.sectors)) != len(self.sectors)
                or any(not isinstance(key, UUID) or not sector or sector != sector.strip()
                       for key, sector in self.sectors)):
            raise ValueError("PORTFOLIO_RESEARCH_SECTOR_SCOPE_INVALID")

    @property
    def digest(self) -> str:
        return configuration_hash({
            "schema": "hope.research.portfolio-scope.v1",
            "market": self.market.value,
            "sectors": [[str(key), sector] for key, sector in sorted(self.sectors)],
            "max_mark_age_seconds": self.max_mark_age_seconds,
            "max_volume_participation": str(self.max_volume_participation),
            "regime_config_sha256": self.regime_config_sha256,
        })


@dataclass(frozen=True, slots=True)
class SectorExposure:
    sector: str
    long_exposure: Decimal
    short_exposure: Decimal
    gross_share: Decimal


@dataclass(frozen=True, slots=True)
class RegimePortfolioObservation:
    market: ResearchMarket
    currency: str
    regime: ResearchRegime | None
    status: str
    scope_sha256: str
    regime_input_sha256: str | None
    valuation: PortfolioValuation
    long_gross_exposure: Decimal
    short_gross_exposure: Decimal
    net_exposure: Decimal
    gross_to_equity: Decimal | None
    cash_to_equity: Decimal | None
    drawdown: Decimal
    sectors: tuple[SectorExposure, ...]
    max_exit_bars_at_observed_volume: Decimal | None


def observe_regime_portfolio(
    ledger: PortfolioLedger,
    context: PITMarketContext,
    decision: RegimeDecision,
    *,
    scope: PortfolioResearchScope,
    expected_scope_sha256: str,
    peak_equity: Decimal,
) -> RegimePortfolioObservation:
    """Calculate exposures using existing signed accounting and visible market marks.

    Cash is the ledger balance, including any short-sale proceeds. The ratio
    describes accounting cash and does not establish unencumbered capital.
    """
    if scope.digest != expected_scope_sha256:
        raise ValueError("PORTFOLIO_RESEARCH_SCOPE_MISMATCH")
    if decision.market is not scope.market:
        raise ValueError("PORTFOLIO_RESEARCH_CROSS_MARKET")
    now = _utc(context.as_of)
    if _utc(decision.as_of) > now:
        raise ValueError("PORTFOLIO_RESEARCH_FUTURE_REGIME")
    if not isinstance(peak_equity, Decimal) or not peak_equity.is_finite() or peak_equity <= ZERO:
        raise ValueError("PORTFOLIO_RESEARCH_PEAK_EQUITY_INVALID")
    taxonomy = dict(scope.sectors)
    positions = {key: value for key, value in ledger.state.positions.items() if value.quantity != ZERO}
    if not positions.keys() <= taxonomy.keys():
        raise ValueError("PORTFOLIO_RESEARCH_SECTOR_UNRESOLVED")
    visible = {bar.instrument_id: bar for bar in context.bars}
    marks = {}
    sector_sizes: dict[str, tuple[Decimal, Decimal]] = {}
    exit_bars = []
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        for instrument, position in positions.items():
            bar = visible.get(str(instrument))
            if bar is None:
                raise ValueError("PORTFOLIO_RESEARCH_MARK_UNAVAILABLE")
            if now - _utc(bar.event_time) > timedelta(seconds=scope.max_mark_age_seconds):
                raise ValueError("PORTFOLIO_RESEARCH_MARK_STALE")
            marks[instrument] = bar.close
            notional = position.quantity * bar.close
            sector = taxonomy[instrument]
            long, short = sector_sizes.get(sector, (ZERO, ZERO))
            sector_sizes[sector] = long + max(ZERO, notional), short + max(ZERO, -notional)
            if bar.volume > ZERO:
                exit_bars.append(abs(position.quantity) / (bar.volume * scope.max_volume_participation))
        valuation = value_portfolio(ledger, marks, now)
        long = sum((values[0] for values in sector_sizes.values()), ZERO)
        short = sum((values[1] for values in sector_sizes.values()), ZERO)
        gross = long + short
        if long - short != valuation.market_value:
            raise ValueError("PORTFOLIO_RESEARCH_EXPOSURE_RECONCILIATION_FAILED")
        sectors = tuple(
            SectorExposure(name, values[0], values[1], sum(values) / gross)
            for name, values in sorted(sector_sizes.items())
        )
        equity = valuation.equity
        peak = max(peak_equity, equity)
        drawdown = (peak - equity) / peak
        utilization = gross / equity if equity > ZERO else None
        cash_share = valuation.cash / equity if equity > ZERO else None

    regime, status = decision.regime, "RESEARCH_ONLY"
    if regime_research_blocker(decision, market=scope.market, at=now,
                               expected_config_sha256=scope.regime_config_sha256) is not None:
        regime, status = None, "NO_TRADE"
    return RegimePortfolioObservation(
        scope.market, RESEARCH_CURRENCIES[scope.market], regime, status, scope.digest, decision.input_sha256,
        valuation, long, short, valuation.market_value, utilization, cash_share, drawdown, sectors,
        max(exit_bars, default=ZERO) if len(exit_bars) == len(positions) else None,
    )


@dataclass(frozen=True, slots=True)
class StrategyPeriodReturn:
    strategy: str
    market: ResearchMarket
    decision: RegimeDecision
    start: datetime
    end: datetime
    net_return: Decimal


@dataclass(frozen=True, slots=True)
class RegimeStrategyCorrelation:
    strategies: tuple[str, str]
    paired_periods: int
    coefficient: Decimal | None


def regime_strategy_correlations(
    returns: tuple[StrategyPeriodReturn, ...], *, market: ResearchMarket, regime: ResearchRegime,
    minimum_periods: int, expected_config_sha256: str,
) -> tuple[RegimeStrategyCorrelation, ...]:
    """Compare identical return windows backed by the same regime evidence."""
    if type(minimum_periods) is not int or minimum_periods < 2:
        raise ValueError("PORTFOLIO_RESEARCH_CORRELATION_SAMPLE_INVALID")
    if not isinstance(market, ResearchMarket) or not isinstance(regime, ResearchRegime):
        raise ValueError("PORTFOLIO_RESEARCH_CORRELATION_SCOPE_INVALID")
    groups: dict[str, dict[tuple[datetime, datetime], Decimal]] = {}
    period_evidence: dict[tuple[datetime, datetime], str | None] = {}
    for item in returns:
        if item.market is not market or item.decision.market is not market:
            raise ValueError("PORTFOLIO_RESEARCH_CROSS_MARKET")
        if item.decision.regime is not regime:
            continue
        period = _utc(item.start), _utc(item.end)
        if (not item.strategy or item.strategy != item.strategy.strip() or period[0] >= period[1]
                or not isinstance(item.net_return, Decimal) or not item.net_return.is_finite()):
            raise ValueError("PORTFOLIO_RESEARCH_RETURN_INVALID")
        blocker = regime_research_blocker(item.decision, market=market, at=period[0],
                                          expected_config_sha256=expected_config_sha256)
        if blocker is not None:
            raise ValueError(blocker)
        group = groups.setdefault(item.strategy, {})
        if period in group:
            raise ValueError("PORTFOLIO_RESEARCH_DUPLICATE_RETURN")
        input_sha256 = item.decision.input_sha256
        if period_evidence.setdefault(period, input_sha256) != input_sha256:
            raise ValueError("PORTFOLIO_RESEARCH_CORRELATION_REGIME_EVIDENCE_MISMATCH")
        group[period] = item.net_return
    if any(left[1] > right[0] for series in groups.values() for left, right in pairwise(sorted(series))):
        raise ValueError("PORTFOLIO_RESEARCH_OVERLAPPING_RETURNS")

    results = []
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        for first, second in combinations(sorted(groups), 2):
            left, right = groups[first], groups[second]
            shared = sorted(left.keys() & right.keys())
            paired = len(shared)
            coefficient = None
            if paired >= minimum_periods:
                left_mean = sum((left[key] for key in shared), ZERO) / paired
                right_mean = sum((right[key] for key in shared), ZERO) / paired
                differences = [(left[key] - left_mean, right[key] - right_mean) for key in shared]
                variance_product = (
                    sum((a * a for a, _ in differences), ZERO) * sum((b * b for _, b in differences), ZERO)
                )
                if variance_product > ZERO:
                    coefficient = sum((a * b for a, b in differences), ZERO) / variance_product.sqrt()
            results.append(RegimeStrategyCorrelation((first, second), paired, coefficient))
    return tuple(results)
