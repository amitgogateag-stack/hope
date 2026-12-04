"""Synthetic forced-cover stress replay over explicit future quote evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import pairwise
from uuid import NAMESPACE_URL, uuid5

from hope.application.backtests.short_research import SyntheticBorrowTerms, synthetic_borrow_charge
from hope.application.backtests.synthetic_short_study import SyntheticShortStudy
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.domain.execution.models import Environment, Order, OrderSide
from hope.domain.execution.simulator import CostModel, ExecutionQuote, Fill, simulate_market_fill
from hope.domain.execution.timeline import ExecutionTimeline
from hope.domain.market_data.models import MarketBar
from hope.domain.portfolio.ledger import PortfolioLedger, PortfolioState
from hope.domain.signal.models import SignalType

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class SyntheticForcedCover:
    status: str
    fills: tuple[Fill, ...]
    remaining_quantity: Decimal
    added_borrow_cost: Decimal
    end_equity: Decimal
    maintenance_shortfall: Decimal
    equity_deficit: Decimal
    final_state: PortfolioState


def replay_synthetic_forced_cover(
    study: SyntheticShortStudy,
    terms: SyntheticBorrowTerms,
    future_quotes: tuple[MarketBar, ...],
    *,
    observed_through: datetime,
    execution_latency: timedelta,
    max_volume_participation: Decimal,
    session_calendar: MarketSessionCalendar,
    costs: CostModel,
) -> SyntheticForcedCover:
    """Stress an outstanding single-instrument short after a maintenance breach.

    The synthetic order persists across sessions. A quote must be observed in
    its own declared session, after the trigger and the order's latency.
    Every fill consumes at most the predeclared fraction of bar volume.
    """
    if not isinstance(max_volume_participation, Decimal) or not max_volume_participation.is_finite() or not ZERO < max_volume_participation <= 1:
        raise ValueError("SYNTHETIC_COVER_INVALID_LIQUIDITY_LIMIT")
    if observed_through.tzinfo is None or observed_through.utcoffset() is None:
        raise ValueError("SYNTHETIC_COVER_TIME_REQUIRES_TIMEZONE")
    cutoff = observed_through.astimezone(UTC)
    latest = study.observations[-1]
    trigger = latest.valuation.as_of.astimezone(UTC)
    if cutoff < trigger or latest.maintenance_shortfall <= 0:
        raise ValueError("SYNTHETIC_COVER_REQUIRES_OBSERVED_BREACH")
    opened = {key: position for key, position in study.adjusted_final_state.positions.items() if position.quantity != 0}
    position = opened.get(terms.instrument_id)
    if terms not in study.borrow_terms or terms.market is not study.market or len(opened) != 1 or position is None or position.quantity >= 0:
        raise ValueError("SYNTHETIC_COVER_POSITION_SCOPE_MISMATCH")
    if any(quote.instrument_id != str(terms.instrument_id) for quote in future_quotes):
        raise ValueError("SYNTHETIC_COVER_QUOTE_SCOPE_MISMATCH")
    event_times = tuple(quote.event_time.astimezone(UTC) for quote in future_quotes)
    if any(left >= right for left, right in pairwise(event_times)):
        raise ValueError("SYNTHETIC_COVER_QUOTE_ORDER_INVALID")

    timeline = ExecutionTimeline.from_decision(trigger, latency=execution_latency)
    remaining = -position.quantity
    order_id = uuid5(NAMESPACE_URL, f"hope:synthetic-cover:{terms.market}:{terms.instrument_id}:{trigger.isoformat()}")
    order = Order(order_id=order_id, signal_id=order_id, instrument_id=terms.instrument_id,
                  side=OrderSide.BUY, quantity=remaining, environment=Environment.BACKTEST, signal_type=SignalType.EXIT)
    ledger = PortfolioLedger.from_state(study.adjusted_final_state, initial_cash=study.simulation.initial_cash)
    fills: list[Fill] = []
    borrow = ZERO
    accrual_anchor = trigger
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        mark = latest.short_gross_exposure / remaining
        last_mark_event = trigger
        visible = sorted(
            (
                (max(time.astimezone(UTC) for time in
                     (quote.available_time, quote.ingestion_time, quote.effective_time) if time is not None),
                 event_time, quote)
                for event_time, quote in zip(event_times, future_quotes, strict=True)
            ),
            key=lambda row: (row[0], row[1]),
        )
        for available_at, event_time, bar in visible:
            if available_at > cutoff:
                break
            if event_time < last_mark_event or not session_calendar.contains(event_time):
                continue
            if event_time > last_mark_event:
                mark, last_mark_event = bar.close, event_time
            if (event_time <= trigger or event_time < timeline.fill_eligible_time or remaining == ZERO
                    or not session_calendar.shares_session(event_time, available_at)):
                continue
            quantity = min(remaining, bar.volume * max_volume_participation)
            if quantity <= ZERO:
                continue
            borrow += synthetic_borrow_charge(remaining * position.average_price, terms.annual_borrow_rate,
                                              available_at - accrual_anchor)
            accrual_anchor = available_at
            quote = ExecutionQuote(terms.instrument_id, event_time, bar.close, bar.close, available_at)
            fill = simulate_market_fill(
                order, quote, uuid5(order_id, str(len(fills))), costs, quantity,
                timeline=timeline.with_fill_time(available_at),
            )
            ledger.apply_fill(fill)
            fills.append(fill)
            remaining -= fill.quantity
        borrow += synthetic_borrow_charge(remaining * position.average_price, terms.annual_borrow_rate,
                                          cutoff - accrual_anchor)
        final_state = PortfolioState(ledger.state.cash - borrow, dict(ledger.state.positions))
        equity = final_state.cash - remaining * mark
        maintenance = remaining * mark * terms.maintenance_margin_rate
        status = "COVERED" if remaining == ZERO else "PARTIALLY_COVERED" if fills else "NO_EXECUTABLE_QUOTE"
        maintenance_shortfall = max(ZERO, maintenance - equity) if remaining else ZERO
        return SyntheticForcedCover(status, tuple(fills), remaining, borrow, equity,
                                    maintenance_shortfall, max(ZERO, -equity), final_state)
