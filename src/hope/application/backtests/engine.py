from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Callable, Iterable, Sequence
from uuid import UUID, NAMESPACE_URL, uuid5

from hope.domain.execution.models import Environment, OrderSide
from hope.domain.execution.simulator import CostModel, ExecutionQuote
from hope.domain.execution.timeline import ExecutionTimeline
from hope.domain.market_data.context import PITMarketContext, build_pit_market_context
from hope.domain.market_data.models import MarketBar
from hope.domain.portfolio.ledger import PortfolioLedger, PortfolioState
from hope.domain.portfolio.valuation import PortfolioValuation, value_portfolio
from hope.domain.risk.models import RiskAssessment
from hope.domain.signal.models import Signal, SignalType
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.application.market_data.quality import DataQualityReport, validate_bars
from hope.application.trading.service import TradingKernel, TradingKernelResult
from hope.application.backtests.analytics import BacktestMetrics, calculate_metrics
from hope.application.backtests.order_actions import ResearchOrderAction, research_order_action
from hope.application.backtests.trades import TradeMetrics, calculate_trade_metrics


@dataclass(frozen=True)
class BacktestEvent:
    event_time: datetime
    bar: MarketBar
    result: TradingKernelResult
    valuation: PortfolioValuation

    @property
    def order_action(self) -> ResearchOrderAction | None:
        return research_order_action(self.result.intent)


@dataclass(frozen=True)
class BacktestDecision:
    decision_time: datetime
    bar: MarketBar
    signal: Signal
    risk: RiskAssessment
    result: TradingKernelResult
    valuation: PortfolioValuation

    @property
    def order_action(self) -> ResearchOrderAction | None:
        return research_order_action(self.result.intent)


@dataclass(frozen=True)
class BacktestResult:
    initial_cash: Decimal
    final_state: PortfolioState
    events: tuple[BacktestEvent, ...]
    valuations: tuple[PortfolioValuation, ...]
    metrics: BacktestMetrics
    unfilled_order_ids: tuple[UUID, ...] = ()
    decisions: tuple[BacktestDecision, ...] = ()

    @property
    def trade_metrics(self) -> TradeMetrics:
        """Derive trade analytics from the chronological execution events."""
        return calculate_trade_metrics(fill for event in self.events if (fill := event.result.fill) is not None)


@dataclass(frozen=True)
class _PendingOrder:
    signal: Signal
    result: TradingKernelResult
    timeline: ExecutionTimeline
    remaining_quantity: Decimal
    fill_sequence: int = 0
    last_fill_event_time: datetime | None = None


StrategyResult = Signal | Sequence[Signal] | None
StrategyFn = Callable[[PITMarketContext], StrategyResult]
PortfolioStrategyFn = Callable[[PITMarketContext, PortfolioState, frozenset[UUID]], StrategyResult]
RiskFn = Callable[[Signal], RiskAssessment]


class BacktestDataQualityError(ValueError):
    """Raised when market data fails the mandatory backtest safety gate."""

    def __init__(self, report: DataQualityReport) -> None:
        self.report = report
        super().__init__("BACKTEST_MARKET_DATA_QUALITY_UNSAFE")


class DeterministicBacktest:
    """Event-aware backtest with explicit PIT and future-quote execution boundaries.

    Signals are evaluated at their decision time. Approved orders may be delayed
    before submission, then remain pending until a later market event supplies an
    executable quote at or after the timeline's fill-eligibility time.
    Availability-only clock points are also processed so a delayed quote can
    execute when it actually becomes visible.

    ``side`` is the strategy's entry direction for the run. ENTRY signals use it;
    EXIT signals use the opposite side so a long or short strategy can complete a
    genuine round trip without changing the signal/audit contract.

    ``max_fill_quantity`` is an explicit deterministic execution constraint. When
    set, each eligible quote fills at most that quantity; otherwise the full
    remaining order quantity is filled.

    ``max_volume_participation`` optionally caps each fill to a declared fraction
    of the quote bar's reported volume.  This is an opt-in research assumption:
    no participation value is inferred from a provider or silently invented.
    """

    def __init__(
        self,
        initial_cash: Decimal,
        cost_model: CostModel,
        *,
        execution_latency: timedelta = timedelta(0),
        order_submission_delay: timedelta = timedelta(0),
        max_fill_quantity: Decimal | None = None,
        max_volume_participation: Decimal | None = None,
    ) -> None:
        self._initial_cash = initial_cash
        self._ledger = PortfolioLedger(initial_cash)
        self._kernel = TradingKernel(self._ledger)
        self._cost_model = cost_model
        self._execution_latency = execution_latency
        self._order_submission_delay = order_submission_delay
        self._max_fill_quantity = max_fill_quantity
        self._max_volume_participation = max_volume_participation
        if execution_latency < timedelta(0):
            raise ValueError("EXECUTION_LATENCY_MUST_BE_NON_NEGATIVE")
        if order_submission_delay < timedelta(0):
            raise ValueError("ORDER_SUBMISSION_DELAY_MUST_BE_NON_NEGATIVE")
        if max_fill_quantity is not None and not max_fill_quantity.is_finite():
            raise ValueError("MAX_FILL_QUANTITY_MUST_BE_FINITE")
        if max_fill_quantity is not None and max_fill_quantity <= 0:
            raise ValueError("MAX_FILL_QUANTITY_MUST_BE_POSITIVE")
        if max_volume_participation is not None and not isinstance(
            max_volume_participation, Decimal
        ):
            raise TypeError("MAX_VOLUME_PARTICIPATION_MUST_BE_DECIMAL")
        if (
            max_volume_participation is not None
            and not max_volume_participation.is_finite()
        ):
            raise ValueError("MAX_VOLUME_PARTICIPATION_MUST_BE_FINITE")
        if (
            max_volume_participation is not None
            and not Decimal("0") < max_volume_participation <= Decimal("1")
        ):
            raise ValueError("MAX_VOLUME_PARTICIPATION_MUST_BE_IN_RANGE")

    def run(
        self,
        bars: Iterable[MarketBar],
        strategy: StrategyFn | None,
        risk: RiskFn,
        side: OrderSide,
        *,
        expected_latest_event_time: datetime | None = None,
        expected_instrument_ids: tuple[str, ...] | None = None,
        expected_interval: timedelta | None = None,
        session_calendar: MarketSessionCalendar | None = None,
        portfolio_strategy: PortfolioStrategyFn | None = None,
    ) -> BacktestResult:
        if (strategy is None) == (portfolio_strategy is None):
            raise ValueError("BACKTEST_REQUIRES_EXACTLY_ONE_STRATEGY")
        ordered: Sequence[MarketBar] = tuple(bars)
        quality = validate_bars(
            ordered,
            expected_latest_event_time=expected_latest_event_time,
            expected_instrument_ids=expected_instrument_ids,
            expected_interval=expected_interval,
            session_calendar=session_calendar,
        )
        if not quality.safe:
            raise BacktestDataQualityError(quality)

        # A backtest run is an independent experiment. Reusing the same configured
        # DeterministicBacktest object must never carry portfolio or order lifecycle
        # state from a prior invocation into the next result.
        self._ledger = PortfolioLedger(self._initial_cash)
        self._kernel = TradingKernel(self._ledger)

        previous_time: datetime | None = None
        events: list[BacktestEvent] = []
        decisions: list[BacktestDecision] = []
        valuations: list[PortfolioValuation] = []
        latest_marks = {}
        pending: list[_PendingOrder] = []
        submitted_signal_ids: set[UUID] = set()

        # Key the clock by actual instants: same-zone datetime equality can
        # collapse distinct observations during a repeated local hour. Retain
        # the supplied representative timestamp and original bar payloads.
        clock_by_instant: dict[datetime, datetime] = {}
        for field in ("event_time", "available_time", "ingestion_time", "effective_time"):
            for bar in ordered:
                timestamp = getattr(bar, field)
                if timestamp is not None:
                    clock_by_instant.setdefault(timestamp.astimezone(UTC), timestamp)
        clock_times = tuple(clock_by_instant[key] for key in sorted(clock_by_instant))

        for current_time in clock_times:
            current_instant = current_time.astimezone(UTC)
            current_bars = tuple(
                sorted(
                    (bar for bar in ordered if bar.event_time.astimezone(UTC) == current_instant),
                    key=lambda bar: (bar.instrument_id, bar.available_time.astimezone(UTC), bar.ingestion_time.astimezone(UTC)),
                )
            )
            if current_bars:
                if previous_time is not None and current_instant < previous_time:
                    raise ValueError("BACKTEST_EVENTS_MUST_BE_NON_DECREASING")
                previous_time = current_instant

            context = build_pit_market_context(tuple(ordered), current_time)
            for visible_bar in context.bars:
                latest_marks[UUID(visible_bar.instrument_id)] = visible_bar.close

            remaining: list[_PendingOrder] = []
            session_open = session_calendar is None or session_calendar.contains(current_time)
            for pending_order in pending:
                timeline = pending_order.timeline
                eligible_quotes = sorted(
                    (
                        visible_bar
                        for visible_bar in context.bars
                        if (
                            visible_bar.instrument_id == str(pending_order.signal.instrument_id)
                            and visible_bar.event_time.astimezone(UTC) > pending_order.signal.decision_time.astimezone(UTC)
                            and visible_bar.event_time.astimezone(UTC) >= timeline.fill_eligible_time.astimezone(UTC)
                            and (
                                pending_order.last_fill_event_time is None
                                or visible_bar.event_time.astimezone(UTC) > pending_order.last_fill_event_time.astimezone(UTC)
                            )
                            and visible_bar.available_time.astimezone(UTC) <= current_instant
                            and (
                                session_calendar is None
                                or (
                                    session_calendar.contains(pending_order.signal.decision_time)
                                    and session_calendar.contains(timeline.order_time)
                                    and session_calendar.contains(visible_bar.event_time)
                                    and session_calendar.contains(visible_bar.available_time)
                                    and _same_session(
                                        session_calendar,
                                        pending_order.signal.decision_time,
                                        timeline.order_time,
                                    )
                                    and _same_session(
                                        session_calendar,
                                        pending_order.signal.decision_time,
                                        current_time,
                                    )
                                    and _same_session(
                                        session_calendar,
                                        visible_bar.available_time,
                                        current_time,
                                    )
                                )
                            )
                        )
                    ),
                    key=lambda candidate: (
                        candidate.event_time.astimezone(UTC),
                        candidate.available_time.astimezone(UTC),
                        candidate.ingestion_time.astimezone(UTC),
                    ),
                )
                if eligible_quotes and session_open:
                    active_result = pending_order.result
                    remaining_quantity = pending_order.remaining_quantity
                    fill_sequence = pending_order.fill_sequence
                    last_fill_event_time = pending_order.last_fill_event_time
                    for quote_bar in eligible_quotes:
                        if remaining_quantity <= 0:
                            break
                        quote = ExecutionQuote(
                            instrument_id=UUID(quote_bar.instrument_id),
                            event_time=quote_bar.event_time,
                            bid=quote_bar.close,
                            ask=quote_bar.close,
                            available_time=quote_bar.available_time,
                        )
                        fill_quantity = remaining_quantity
                        if self._max_fill_quantity is not None:
                            fill_quantity = min(fill_quantity, self._max_fill_quantity)
                        if self._max_volume_participation is not None:
                            fill_quantity = min(
                                fill_quantity,
                                quote_bar.volume * self._max_volume_participation,
                            )
                        if fill_quantity <= 0:
                            continue
                        execution = self._kernel.execute_order(
                            active_result.intent,
                            active_result.order_id,
                            quote,
                            self._cost_model,
                            decision_time=pending_order.signal.decision_time,
                            fill_id=uuid5(
                                NAMESPACE_URL,
                                f"hope:backtest:{pending_order.signal.signal_id}:fill:{fill_sequence}",
                            ),
                            timeline=timeline.with_fill_time(current_time),
                            quantity=fill_quantity,
                        )
                        complete_result = TradingKernelResult(
                            intent=execution.intent,
                            order_id=execution.order_id,
                            fill=execution.fill,
                            portfolio_state=execution.portfolio_state,
                            audit_events=active_result.audit_events + execution.audit_events,
                        )
                        valuation = value_portfolio(self._ledger, latest_marks, current_time)
                        events.append(BacktestEvent(current_time, quote_bar, complete_result, valuation))
                        remaining_quantity -= execution.fill.quantity
                        active_result = complete_result
                        fill_sequence += 1
                        last_fill_event_time = quote_bar.event_time
                    if remaining_quantity > 0:
                        remaining.append(_PendingOrder(
                            pending_order.signal,
                            active_result,
                            pending_order.timeline,
                            remaining_quantity,
                            fill_sequence,
                            last_fill_event_time,
                        ))
                else:
                    remaining.append(pending_order)
            pending = remaining

            if current_bars:
                current_bars_by_instrument: dict[UUID, MarketBar] = {}
                for current_bar in current_bars:
                    try:
                        instrument_id = UUID(current_bar.instrument_id)
                    except ValueError as exc:
                        raise ValueError("INVALID_BAR_INSTRUMENT_ID") from exc
                    if (
                        current_bar.available_time.astimezone(UTC) <= current_instant
                        and current_bar.ingestion_time.astimezone(UTC) <= current_instant
                        and (
                            current_bar.effective_time is None
                            or current_bar.effective_time.astimezone(UTC) <= current_instant
                        )
                    ):
                        current_bars_by_instrument[instrument_id] = current_bar
                current_instrument_ids = set(current_bars_by_instrument)

                clock_signals: dict[UUID, Signal] = {}
                if portfolio_strategy is not None:
                    state = self._ledger.state
                    proposed = portfolio_strategy(
                        context, PortfolioState(state.cash, dict(state.positions)),
                        frozenset(order.signal.instrument_id for order in pending),
                    )
                else:
                    assert strategy is not None
                    proposed = strategy(context)
                for signal in _normalize_strategy_signals(proposed):
                    existing = clock_signals.get(signal.signal_id)
                    if existing is not None:
                        if existing != signal:
                            raise ValueError("SIGNAL_ID_REUSED_WITH_DIFFERENT_CONTENT")
                        raise ValueError("DUPLICATE_SIGNAL_ID")
                    clock_signals[signal.signal_id] = signal

                for signal in clock_signals.values():
                    if signal.signal_id in submitted_signal_ids:
                        raise ValueError("DUPLICATE_SIGNAL_ID")
                    if signal.instrument_id not in current_instrument_ids:
                        raise ValueError("SIGNAL_INSTRUMENT_NOT_UPDATED_AT_CONTEXT")
                    if signal.decision_time.astimezone(UTC) > context.as_of.astimezone(UTC):
                        raise ValueError("SIGNAL_DECISION_AFTER_CONTEXT")
                    if signal.decision_time.astimezone(UTC) != context.as_of.astimezone(UTC):
                        raise ValueError("SIGNAL_DECISION_MUST_MATCH_CONTEXT")
                    signal.assert_point_in_time(context.as_of)
                    submitted_signal_ids.add(signal.signal_id)

                    assessment = risk(signal)
                    timeline = ExecutionTimeline.from_decision(
                        signal.decision_time,
                        latency=self._execution_latency,
                        order_submission_delay=self._order_submission_delay,
                    )
                    submission = self._kernel.process(
                        signal,
                        assessment,
                        _order_side_for_signal(signal, side),
                        Environment.BACKTEST,
                        None,
                        None,
                        order_id=uuid5(
                            NAMESPACE_URL,
                            f"hope:backtest:{signal.signal_id}:order",
                        ),
                        timeline=timeline,
                    )
                    decision_valuation = value_portfolio(self._ledger, latest_marks, current_time)
                    decisions.append(
                        BacktestDecision(
                            decision_time=current_time,
                            bar=current_bars_by_instrument[signal.instrument_id],
                            signal=signal,
                            risk=assessment,
                            result=submission,
                            valuation=decision_valuation,
                        )
                    )
                    if submission.intent is not None:
                        pending.append(_PendingOrder(
                            signal,
                            submission,
                            timeline,
                            submission.intent.quantity,
                        ))

            valuations.append(value_portfolio(self._ledger, latest_marks, current_time))

        return BacktestResult(
            initial_cash=self._ledger.initial_cash,
            final_state=self._ledger.state,
            events=tuple(events),
            valuations=tuple(valuations),
            metrics=calculate_metrics(tuple(valuations)),
            unfilled_order_ids=tuple(item.result.order_id for item in pending),
            decisions=tuple(decisions),
        )


def _normalize_strategy_signals(result: StrategyResult) -> tuple[Signal, ...]:
    if result is None:
        return ()
    if isinstance(result, Signal):
        return (result,)
    signals = tuple(result)
    if any(not isinstance(signal, Signal) for signal in signals):
        raise ValueError("STRATEGY_RETURNED_INVALID_SIGNAL_BATCH")
    return signals


def _order_side_for_signal(signal: Signal, entry_side: OrderSide) -> OrderSide:
    if signal.signal_type is SignalType.ENTRY:
        return entry_side
    if signal.signal_type is SignalType.EXIT:
        return OrderSide.SELL if entry_side is OrderSide.BUY else OrderSide.BUY
    raise ValueError("UNSUPPORTED_SIGNAL_TYPE")


def _same_session(
    calendar: MarketSessionCalendar,
    first: datetime,
    second: datetime,
) -> bool:
    return any(
        session_open <= first < session_close
        and session_open <= second < session_close
        for session_open, session_close in calendar.sessions
    )
