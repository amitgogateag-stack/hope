from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from hope.application.backtests.engine import BacktestDataQualityError, DeterministicBacktest
from hope.domain.audit.models import AuditEventType
from hope.domain.execution.models import OrderSide
from hope.domain.execution.simulator import CostModel
from hope.domain.market_data.models import MarketBar
from hope.domain.risk.models import RiskAssessment, RiskDecision
from hope.domain.signal.models import Signal, SignalType
from uuid import UUID


UTC = timezone.utc
INSTRUMENT = "11111111-1111-1111-1111-111111111111"


def bar(at: datetime) -> MarketBar:
    return MarketBar(
        instrument_id=INSTRUMENT,
        event_time=at,
        available_time=at,
        ingestion_time=at,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1000"),
    )


def backtest() -> DeterministicBacktest:
    return DeterministicBacktest(Decimal("10000"), CostModel(version="test"))


def no_strategy(_context):
    return None


def no_risk(_signal):
    raise AssertionError("risk must not run when data-quality gate fails")


def test_backtest_rejects_empty_market_data_before_strategy_execution():
    with pytest.raises(BacktestDataQualityError) as exc:
        backtest().run([], no_strategy, no_risk, OrderSide.BUY)

    assert exc.value.report.empty_input is True
    assert exc.value.report.safe is False


def test_backtest_rejects_duplicate_market_data_before_strategy_execution():
    timestamp = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    bars = [bar(timestamp), bar(timestamp)]

    with pytest.raises(BacktestDataQualityError) as exc:
        backtest().run(bars, no_strategy, no_risk, OrderSide.BUY)

    assert exc.value.report.duplicate_keys == ((INSTRUMENT, timestamp),)
    assert exc.value.report.safe is False


def test_backtest_accepts_valid_ordered_market_data():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    bars = [bar(first), bar(first + timedelta(minutes=1))]

    result = backtest().run(bars, no_strategy, no_risk, OrderSide.BUY)

    assert len(result.valuations) == 2
    assert result.unfilled_order_ids == ()


def test_backtest_rejects_signal_decision_after_context_availability():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = Signal(
        signal_id=UUID("22222222-2222-2222-2222-222222222222"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first + timedelta(minutes=1),
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="0" * 64,
    )

    def future_decision(_context):
        return signal

    with pytest.raises(ValueError, match="SIGNAL_DECISION_AFTER_CONTEXT"):
        backtest().run((bar(first),), future_decision, no_risk, OrderSide.BUY)


def test_backtest_rejects_signal_decision_before_context_availability():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = Signal(
        signal_id=UUID("44444444-4444-4444-4444-444444444444"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first - timedelta(minutes=1),
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="2" * 64,
    )

    with pytest.raises(ValueError, match="SIGNAL_DECISION_MUST_MATCH_CONTEXT"):
        backtest().run((bar(first),), lambda _context: signal, no_risk, OrderSide.BUY)


def test_backtest_fill_event_preserves_submission_audit_lifecycle():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    fill_time = first + timedelta(minutes=1)
    signal = Signal(
        signal_id=UUID("22222222-2222-2222-2222-222222222222"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="0" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="TEST_APPROVED",
        approved_quantity=Decimal("1"),
    )

    calls = 0

    def strategy(_context):
        nonlocal calls
        calls += 1
        return signal if calls == 1 else None

    def risk(_signal):
        return assessment

    result = backtest().run((bar(first), bar(fill_time)), strategy, risk, OrderSide.BUY)

    assert calls == 2
    assert len(result.events) == 1
    assert tuple(event.event_type for event in result.events[0].result.audit_events) == (
        AuditEventType.SIGNAL_ACCEPTED,
        AuditEventType.RISK_APPROVED,
        AuditEventType.ORDER_CREATED,
        AuditEventType.FILL_CREATED,
        AuditEventType.PORTFOLIO_UPDATED,
    )
    assert result.events[0].result.fill is not None
    assert result.events[0].result.fill.fill_time == fill_time
    assert result.events[0].result.audit_events[-2].event_time == fill_time
    assert result.events[0].result.audit_events[-1].event_time == fill_time


def test_backtest_rejects_duplicate_signal_id_before_second_submission():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = Signal(
        signal_id=UUID("33333333-3333-3333-3333-333333333333"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="1" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="TEST_APPROVED",
        approved_quantity=Decimal("1"),
    )

    def strategy(_context):
        return signal

    with pytest.raises(ValueError, match="DUPLICATE_SIGNAL_ID"):
        backtest().run((bar(first), bar(first + timedelta(minutes=1))), strategy, lambda _signal: assessment, OrderSide.BUY)


def test_backtest_delays_fill_until_quote_availability():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    available = second + timedelta(minutes=5)
    delayed = MarketBar(
        instrument_id=INSTRUMENT,
        event_time=second,
        available_time=available,
        ingestion_time=available,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1000"),
    )
    signal = Signal(
        signal_id=UUID("55555555-5555-5555-5555-555555555555"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="3" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="TEST_APPROVED",
        approved_quantity=Decimal("1"),
    )

    result = backtest().run(
        (bar(first), delayed),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert len(result.events) == 1
    assert result.events[0].event_time == available
    assert result.events[0].result.fill is not None
    assert result.events[0].result.fill.fill_time == available
    assert result.unfilled_order_ids == ()


@pytest.mark.parametrize(
    ("instrument_id", "signal_id"),
    [
        (
            "11111111-1111-1111-1111-111111111111",
            "51515151-5151-5151-5151-515151515151",
        ),
        (
            "22222222-2222-2222-2222-222222222222",
            "52525252-5252-5252-5252-525252525252",
        ),
    ],
    ids=("india-synthetic", "usa-synthetic"),
)
def test_backtest_waits_for_effective_time_before_filling_final_quote(
    instrument_id,
    signal_id,
):
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    quote_time = first + timedelta(minutes=1)
    effective_time = quote_time + timedelta(minutes=5)
    first_bar = bar(first).model_copy(update={"instrument_id": instrument_id})
    delayed = MarketBar(
        instrument_id=instrument_id,
        event_time=quote_time,
        available_time=quote_time,
        ingestion_time=quote_time,
        effective_time=effective_time,
        open=Decimal("120"),
        high=Decimal("121"),
        low=Decimal("119"),
        close=Decimal("120"),
        volume=Decimal("1000"),
    )
    signal = Signal(
        signal_id=UUID(signal_id),
        instrument_id=UUID(instrument_id),
        strategy_version="synthetic-effective-clock-v1",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="8" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="SYNTHETIC_TEST_APPROVED",
        approved_quantity=Decimal("1"),
    )

    result = backtest().run(
        (first_bar, delayed),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert len(result.events) == 1
    assert result.events[0].event_time == effective_time
    assert result.events[0].result.fill is not None
    assert result.events[0].result.fill.fill_time == effective_time
    assert result.events[0].bar == delayed
    assert result.unfilled_order_ids == ()


def test_backtest_rejects_signal_for_current_bar_with_future_effective_time():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    delayed = bar(second).model_copy(
        update={"effective_time": second + timedelta(minutes=5)}
    )
    signal = Signal(
        signal_id=UUID("53535353-5353-5353-5353-535353535353"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="synthetic-effective-clock-v1",
        decision_time=second,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="9" * 64,
    )

    with pytest.raises(ValueError, match="SIGNAL_INSTRUMENT_NOT_UPDATED_AT_CONTEXT"):
        backtest().run(
            (bar(first), delayed),
            lambda context: signal if context.as_of == second else None,
            no_risk,
            OrderSide.BUY,
        )


def test_backtest_context_does_not_advance_past_current_event_for_delayed_data():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    delayed = MarketBar(
        instrument_id=INSTRUMENT,
        event_time=second,
        available_time=second + timedelta(minutes=5),
        ingestion_time=second + timedelta(minutes=5),
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1000"),
    )
    observed = []

    def strategy(context):
        observed.append((context.as_of, tuple(b.event_time for b in context.bars)))
        return None

    backtest().run((bar(first), delayed), strategy, no_risk, OrderSide.BUY)

    assert observed == [
        (first, (first,)),
        (second, (first,)),
    ]


def test_backtest_rejects_signal_for_current_bar_that_is_not_yet_visible():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    delayed = MarketBar(
        instrument_id=INSTRUMENT,
        event_time=second,
        available_time=second + timedelta(minutes=5),
        ingestion_time=second + timedelta(minutes=5),
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1000"),
    )
    signal = Signal(
        signal_id=UUID("99999999-9999-9999-9999-999999999999"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=second,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="7" * 64,
    )

    with pytest.raises(ValueError, match="SIGNAL_INSTRUMENT_NOT_UPDATED_AT_CONTEXT"):
        backtest().run(
            (bar(first), delayed),
            lambda context: signal if context.as_of == second else None,
            no_risk,
            OrderSide.BUY,
        )


def test_backtest_valuation_adopts_delayed_mark_when_it_becomes_available():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    third = second + timedelta(minutes=1)
    fourth = third + timedelta(minutes=1)
    other_instrument = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    delayed = MarketBar(
        instrument_id=INSTRUMENT,
        event_time=third,
        available_time=fourth,
        ingestion_time=fourth,
        open=Decimal("130"),
        high=Decimal("131"),
        low=Decimal("129"),
        close=Decimal("130"),
        volume=Decimal("1000"),
    )
    later_other = MarketBar(
        instrument_id=other_instrument,
        event_time=fourth,
        available_time=fourth,
        ingestion_time=fourth,
        open=Decimal("50"),
        high=Decimal("51"),
        low=Decimal("49"),
        close=Decimal("50"),
        volume=Decimal("1000"),
    )
    signal = Signal(
        signal_id=UUID("66666666-6666-6666-6666-666666666666"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="4" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="TEST_APPROVED",
        approved_quantity=Decimal("1"),
    )

    result = backtest().run(
        (bar(first), bar(second), delayed, later_other),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert result.valuations[2].market_value == Decimal("100")
    assert result.valuations[3].market_value == Decimal("130")


def test_backtest_executes_delayed_quote_at_availability_without_later_market_event():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    available = second + timedelta(minutes=5)
    delayed = MarketBar(
        instrument_id=INSTRUMENT,
        event_time=second,
        available_time=available,
        ingestion_time=available,
        open=Decimal("120"),
        high=Decimal("121"),
        low=Decimal("119"),
        close=Decimal("120"),
        volume=Decimal("1000"),
    )
    signal = Signal(
        signal_id=UUID("77777777-7777-7777-7777-777777777777"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="5" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="TEST_APPROVED",
        approved_quantity=Decimal("1"),
    )

    result = backtest().run(
        (bar(first), delayed),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert len(result.events) == 1
    assert result.events[0].event_time == available
    assert result.events[0].result.fill is not None
    assert result.events[0].result.fill.fill_time == available
    assert result.unfilled_order_ids == ()


def test_backtest_evaluates_strategy_once_per_same_time_market_context():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    instrument_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    instrument_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    bars = (
        MarketBar(
            instrument_id=instrument_b,
            event_time=first,
            available_time=first,
            ingestion_time=first,
            open=Decimal("100"), high=Decimal("101"), low=Decimal("99"), close=Decimal("100"), volume=Decimal("1000"),
        ),
        MarketBar(
            instrument_id=instrument_a,
            event_time=first,
            available_time=first,
            ingestion_time=first,
            open=Decimal("100"), high=Decimal("101"), low=Decimal("99"), close=Decimal("100"), volume=Decimal("1000"),
        ),
    )
    observed = []

    def strategy(context):
        observed.append(context.as_of)
        return None

    backtest().run(bars, strategy, no_risk, OrderSide.BUY)

    assert observed == [first]


def test_backtest_emits_one_valuation_per_clock_time_for_same_time_multi_instrument_bars():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    instrument_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    instrument_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    bars = (
        MarketBar(
            instrument_id=instrument_b,
            event_time=first,
            available_time=first,
            ingestion_time=first,
            open=Decimal("100"), high=Decimal("101"), low=Decimal("99"), close=Decimal("100"), volume=Decimal("1000"),
        ),
        MarketBar(
            instrument_id=instrument_a,
            event_time=first,
            available_time=first,
            ingestion_time=first,
            open=Decimal("100"), high=Decimal("101"), low=Decimal("99"), close=Decimal("100"), volume=Decimal("1000"),
        ),
        MarketBar(
            instrument_id=instrument_a,
            event_time=second,
            available_time=second,
            ingestion_time=second,
            open=Decimal("101"), high=Decimal("102"), low=Decimal("100"), close=Decimal("101"), volume=Decimal("1000"),
        ),
        MarketBar(
            instrument_id=instrument_b,
            event_time=second,
            available_time=second,
            ingestion_time=second,
            open=Decimal("99"), high=Decimal("100"), low=Decimal("98"), close=Decimal("99"), volume=Decimal("1000"),
        ),
    )

    result = backtest().run(bars, no_strategy, no_risk, OrderSide.BUY)

    assert tuple(valuation.as_of for valuation in result.valuations) == (first, second)

def test_backtest_processes_quote_when_ingestion_lags_provider_availability():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    second = first + timedelta(minutes=1)
    ingested = second + timedelta(minutes=5)
    delayed = MarketBar(
        instrument_id=INSTRUMENT,
        event_time=second,
        available_time=second,
        ingestion_time=ingested,
        open=Decimal("120"),
        high=Decimal("121"),
        low=Decimal("119"),
        close=Decimal("120"),
        volume=Decimal("1000"),
    )
    signal = Signal(
        signal_id=UUID("88888888-8888-8888-8888-888888888888"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="6" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="TEST_APPROVED",
        approved_quantity=Decimal("1"),
    )

    result = backtest().run(
        (bar(first), delayed),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert tuple(valuation.as_of for valuation in result.valuations) == (
        first,
        second,
        ingested,
    )
    assert result.valuations[1].market_value == Decimal("0")
    assert result.valuations[2].market_value == Decimal("120")
    assert len(result.events) == 1
    assert result.events[0].event_time == ingested
    assert result.events[0].result.fill is not None
    assert result.events[0].result.fill.fill_time == ingested
    assert result.unfilled_order_ids == ()
