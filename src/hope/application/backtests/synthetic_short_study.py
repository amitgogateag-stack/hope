"""Borrow-adjusted evidence for an explicitly synthetic short backtest."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Iterable
from uuid import UUID

from hope.application.backtests.analytics import BacktestMetrics, calculate_metrics
from hope.application.backtests.engine import BacktestResult, DeterministicBacktest, RiskFn, StrategyFn
from hope.application.backtests.order_actions import ResearchOrderAction
from hope.application.backtests.short_research import (
    SyntheticBorrowTerms,
    assess_synthetic_short_entry,
    synthetic_borrow_charge,
)
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.domain.execution.models import OrderSide
from hope.domain.market_data.context import build_pit_market_context
from hope.domain.market_data.models import MarketBar
from hope.domain.portfolio.ledger import PortfolioState
from hope.domain.portfolio.valuation import PortfolioValuation
from hope.domain.strategy_family import ResearchMarket

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class SyntheticShortObservation:
    valuation: PortfolioValuation
    borrow_charged: Decimal
    cumulative_borrow_cost: Decimal
    short_gross_exposure: Decimal
    net_exposure: Decimal
    initial_margin_required: Decimal
    maintenance_shortfall: Decimal


@dataclass(frozen=True, slots=True)
class SyntheticShortStudy:
    market: ResearchMarket
    simulation: BacktestResult
    adjusted_final_state: PortfolioState
    observations: tuple[SyntheticShortObservation, ...]
    metrics: BacktestMetrics
    borrow_terms: tuple[SyntheticBorrowTerms, ...]


def run_synthetic_short_study(
    backtest: DeterministicBacktest,
    bars: Iterable[MarketBar],
    strategy: StrategyFn,
    risk: RiskFn,
    *,
    market: ResearchMarket,
    borrow_terms: tuple[SyntheticBorrowTerms, ...],
    session_calendar: MarketSessionCalendar,
    expected_interval: timedelta,
) -> SyntheticShortStudy:
    """Certify a hypothetical fill stream and deduct explicit synthetic carrying costs.

    Borrow is proportional to the entry notional held since the prior simulation
    clock. Proceeds are excluded from equity capital. A maintenance shortfall is
    reported as an adverse outcome and does not invent a forced fill.
    """
    terms = {item.instrument_id: item for item in borrow_terms}
    if not terms or len(terms) != len(borrow_terms) or any(item.market is not market for item in borrow_terms):
        raise ValueError("SYNTHETIC_SHORT_TERMS_SCOPE_INVALID")
    ordered = tuple(bars)
    simulation = backtest.run(
        ordered, strategy, risk, OrderSide.SELL, session_calendar=session_calendar,
        expected_interval=expected_interval, expected_instrument_ids=tuple(sorted(map(str, terms))),
    )
    observations = []
    decisions = {item.signal.signal_id: item.decision_time for item in simulation.decisions}
    pending = iter(simulation.events)
    event = next(pending, None)
    state = PortfolioState(simulation.initial_cash, {})
    cumulative = ZERO
    previous: datetime | None = None

    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        for raw in simulation.valuations:
            now = raw.as_of.astimezone(UTC)
            charged = ZERO
            if previous is not None:
                charged = sum((
                    synthetic_borrow_charge(-pos.quantity * pos.average_price,
                                            terms[key].annual_borrow_rate, now - previous)
                    for key, pos in state.positions.items() if pos.quantity < 0
                ), ZERO)
                cumulative += charged
            previous = now
            marks = {
                UUID(bar.instrument_id): bar.close
                for bar in build_pit_market_context(ordered, raw.as_of).bars
            }
            while event is not None and event.event_time.astimezone(UTC) == now:
                fill = event.result.fill
                intent = event.result.intent
                if fill is None or intent is None or fill.fill_time is None or fill.fill_time.astimezone(UTC) != now:
                    raise ValueError("SYNTHETIC_SHORT_FILL_EVIDENCE_INVALID")
                if event.order_action is ResearchOrderAction.SELL_SHORT:
                    entry_terms = terms[fill.instrument_id]
                    existing = state.positions.get(fill.instrument_id)
                    position_size = -existing.quantity if existing is not None else ZERO
                    if position_size + fill.quantity > entry_terms.available_quantity:
                        raise ValueError("SYNTHETIC_SHORT_INSUFFICIENT_INCREMENTAL_BORROW")
                    net, _, initial, _ = _exposures(state, marks, terms)
                    equity = state.cash + net - cumulative
                    # Existing collateral remains encumbered. A worse simulated
                    # fill is also an immediate mark-to-market loss.
                    execution_loss = max(ZERO, (marks[fill.instrument_id] - fill.price) * fill.quantity)
                    capital = max(ZERO, equity - initial - execution_loss)
                    for clock in (decisions[fill.signal_id], now):
                        entry = assess_synthetic_short_entry(
                            entry_terms, market=market, instrument_id=fill.instrument_id, decision_at=clock,
                            quantity=fill.quantity, price=max(fill.price, marks[fill.instrument_id]),
                            unencumbered_equity=capital, entry_cost=fill.commission,
                        )
                        if not entry.feasible:
                            raise ValueError(f"SYNTHETIC_SHORT_{entry.reason}")
                elif event.order_action is not ResearchOrderAction.BUY_TO_COVER:
                    raise ValueError("SYNTHETIC_SHORT_UNEXPECTED_ORDER_ACTION")
                state = event.result.portfolio_state
                event = next(pending, None)
            net, gross, initial, maintenance = _exposures(state, marks, terms)
            if raw.cash != state.cash or raw.market_value != net:
                raise ValueError("SYNTHETIC_SHORT_LEDGER_RECONCILIATION_FAILED")
            adjusted = replace(raw, cash=raw.cash - cumulative, equity=raw.equity - cumulative,
                               total_pnl=raw.total_pnl - cumulative)
            observations.append(SyntheticShortObservation(
                adjusted, charged, cumulative, gross, net, initial, max(ZERO, maintenance - adjusted.equity),
            ))

    if event is not None:
        raise ValueError("SYNTHETIC_SHORT_UNRECONCILED_EVENTS")
    return SyntheticShortStudy(
        market, simulation, PortfolioState(state.cash - cumulative, dict(state.positions)),
        tuple(observations), calculate_metrics(tuple(item.valuation for item in observations)), borrow_terms,
    )


def _exposures(state: PortfolioState, marks: dict[UUID, Decimal],
               terms: dict[UUID, SyntheticBorrowTerms]) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    gross = initial = maintenance = ZERO
    for instrument, position in state.positions.items():
        if position.quantity > 0:
            raise ValueError("SYNTHETIC_SHORT_UNEXPECTED_LONG_POSITION")
        if position.quantity == 0:
            continue
        notional = -position.quantity * marks[instrument]
        gross += notional
        initial += notional * terms[instrument].initial_margin_rate
        maintenance += notional * terms[instrument].maintenance_margin_rate
    return -gross, gross, initial, maintenance
