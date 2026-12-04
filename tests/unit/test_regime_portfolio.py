from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from hope.application.experiments.market_regime import RegimeDecision
from hope.application.experiments.regime_portfolio import (
    PortfolioResearchScope,
    StrategyPeriodReturn,
    observe_regime_portfolio,
    regime_strategy_correlations,
)
from hope.domain.market_data.context import build_pit_market_context
from hope.domain.market_data.models import MarketBar
from hope.domain.portfolio.ledger import PortfolioLedger, PortfolioState, PositionState
from hope.domain.strategy_family import ResearchMarket, ResearchRegime

D = Decimal
NOW = datetime(2026, 12, 4, tzinfo=UTC)
CONFIG = "a" * 64
A, B = uuid4(), uuid4()


def decision(market, at=NOW):
    return RegimeDecision(market, at, CONFIG, "b" * 64, ResearchRegime.BEAR_TREND,
                          "PERSISTENT_CLASSIFICATION", None, at, at + timedelta(minutes=5))


def make_bar(key, price, volume, at=NOW):
    return MarketBar(instrument_id=str(key), event_time=at, available_time=at, ingestion_time=at,
                     open=price, high=price, low=price, close=price, volume=volume)


@pytest.mark.parametrize(("market", "currency"), [(ResearchMarket.INDIA, "INR"), (ResearchMarket.USA, "USD")])
def test_regime_portfolio_reconciles_signed_exposure_liquidity_and_sectors(market, currency):
    scope = PortfolioResearchScope(market, ((A, "TECHNOLOGY"), (B, "FINANCIALS")), 120, D(".1"), CONFIG)
    ledger = PortfolioLedger.from_state(PortfolioState(D(850), {
        A: PositionState(A, D(4), D(100), D(0), D(0)),
        B: PositionState(B, D(-5), D(50), D(0), D(0)),
    }), initial_cash=D(1000))
    bars = (make_bar(A, 100, 40), make_bar(B, 50, 25))
    result = observe_regime_portfolio(
        ledger, build_pit_market_context(bars, NOW), decision(market), scope=scope,
        expected_scope_sha256=scope.digest, peak_equity=D(1250),
    )
    assert (result.currency, result.regime, result.status) == (currency, ResearchRegime.BEAR_TREND, "RESEARCH_ONLY")
    assert result.valuation.equity == 1000
    assert (result.long_gross_exposure, result.short_gross_exposure, result.net_exposure) == (400, 250, 150)
    assert (result.gross_to_equity, result.cash_to_equity, result.drawdown) == (D(".65"), D(".85"), D(".2"))
    assert [row.sector for row in result.sectors] == ["FINANCIALS", "TECHNOLOGY"]
    assert sum(row.gross_share for row in result.sectors) == 1
    assert result.max_exit_bars_at_observed_volume == 2

    no_volume = (bars[0], make_bar(B, 50, 0))
    old_regime = decision(market, NOW - timedelta(minutes=6))
    result = observe_regime_portfolio(
        ledger, build_pit_market_context(no_volume, NOW), old_regime, scope=scope,
        expected_scope_sha256=scope.digest, peak_equity=D(1250),
    )
    assert (result.regime, result.status, result.max_exit_bars_at_observed_volume) == (None, "NO_TRADE", None)
    with pytest.raises(ValueError, match="MARK_STALE"):
        observe_regime_portfolio(
            ledger, build_pit_market_context((bars[0], make_bar(B, 50, 20, NOW - timedelta(seconds=121))), NOW),
            decision(market), scope=scope, expected_scope_sha256=scope.digest, peak_equity=D(1250),
        )


@pytest.mark.parametrize(("market", "other_market"), [
    (ResearchMarket.INDIA, ResearchMarket.USA),
    (ResearchMarket.USA, ResearchMarket.INDIA),
])
def test_regime_correlation_requires_aligned_and_causal_returns(market, other_market):
    regime = ResearchRegime.BEAR_TREND
    minutes = timedelta(minutes=1)
    returns = tuple(
        StrategyPeriodReturn(strategy, market,
                             replace(decision(market, NOW + index * minutes), input_sha256=str(index) * 64),
                             NOW + index * minutes, NOW + (index + 1) * minutes, D(value))
        for strategy, values in (("A", [1, 2, 3]), ("B", [3, 2, 1]), ("C", [0, 0]), ("D", [1]))
        for index, value in enumerate(values)
    )

    def correlations(rows):
        return {result.strategies: result for result in regime_strategy_correlations(
            rows, market=market, regime=regime, minimum_periods=2, expected_config_sha256=CONFIG,
        )}

    pairs = correlations(returns)
    assert pairs["A", "B"].coefficient == -1
    assert pairs["A", "D"].paired_periods == 1 and pairs["A", "D"].coefficient is None
    assert pairs["A", "C"].paired_periods == 2 and pairs["A", "C"].coefficient is None
    with pytest.raises(ValueError, match="DUPLICATE_RETURN"):
        correlations((*returns, returns[0]))
    with pytest.raises(ValueError, match="OVERLAPPING_RETURNS"):
        correlations((replace(returns[0], end=NOW + 2 * minutes), *returns[1:]))
    with pytest.raises(ValueError, match="FROM_FUTURE"):
        correlations((replace(returns[0], decision=decision(market, NOW + minutes)), *returns[1:]))
    with pytest.raises(ValueError, match="CROSS_MARKET"):
        correlations((replace(returns[0], market=other_market), *returns[1:]))
    with pytest.raises(ValueError, match="CORRELATION_REGIME_EVIDENCE_MISMATCH"):
        alternate_evidence = replace(returns[0].decision, input_sha256="c" * 64)
        correlations((replace(returns[0], decision=alternate_evidence), *returns[1:]))
