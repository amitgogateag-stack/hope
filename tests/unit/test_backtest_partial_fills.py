from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest

from hope.application.backtests.engine import DeterministicBacktest
from hope.domain.audit.validator import validate_audit_sequence
from hope.domain.execution.models import OrderSide
from hope.domain.execution.simulator import CostModel
from hope.domain.market_data.models import MarketBar
from hope.domain.risk.models import RiskAssessment, RiskDecision
from hope.domain.signal.models import Signal, SignalType


UTC = timezone.utc
INSTRUMENT = "11111111-1111-1111-1111-111111111111"
OTHER_INSTRUMENT = "33333333-3333-3333-3333-333333333333"


def bar(
    at: datetime,
    close: str = "100",
    instrument_id: str = INSTRUMENT,
) -> MarketBar:
    price = Decimal(close)
    return MarketBar(
        instrument_id=instrument_id,
        event_time=at,
        available_time=at,
        ingestion_time=at,
        open=price,
        high=price + Decimal("1"),
        low=price - Decimal("1"),
        close=price,
        volume=Decimal("1000"),
    )


def make_signal(at: datetime) -> Signal:
    return Signal(
        signal_id=UUID("22222222-2222-2222-2222-222222222222"),
        instrument_id=UUID(INSTRUMENT),
        strategy_version="test",
        decision_time=at,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="7" * 64,
    )


def make_assessment(signal: Signal) -> RiskAssessment:
    return RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="TEST_APPROVED",
        approved_quantity=Decimal("10"),
    )


def test_backtest_accumulates_deterministic_partial_fills_until_order_is_complete():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = make_signal(first)
    assessment = make_assessment(signal)
    result = DeterministicBacktest(
        Decimal("10000"), CostModel(version="test"), max_fill_quantity=Decimal("4")
    ).run(
        (
            bar(first),
            bar(first + timedelta(minutes=1), "101"),
            bar(first + timedelta(minutes=2), "102"),
            bar(first + timedelta(minutes=3), "103"),
        ),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert len(result.events) == 3
    assert [event.result.fill.quantity for event in result.events] == [
        Decimal("4"), Decimal("4"), Decimal("2")
    ]
    assert len({event.result.fill.fill_id for event in result.events}) == 3
    assert result.final_state.positions[UUID(INSTRUMENT)].quantity == Decimal("10")
    assert result.unfilled_order_ids == ()


def test_backtest_partial_fill_accumulates_a_valid_audit_lifecycle():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = make_signal(first)
    assessment = make_assessment(signal)
    result = DeterministicBacktest(
        Decimal("10000"), CostModel(version="test"), max_fill_quantity=Decimal("4")
    ).run(
        (
            bar(first),
            bar(first + timedelta(minutes=1), "101"),
            bar(first + timedelta(minutes=2), "102"),
            bar(first + timedelta(minutes=3), "103"),
        ),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    audit_events = result.events[-1].result.audit_events
    validate_audit_sequence(audit_events)
    fill_events = [event for event in audit_events if event.event_type.value == "FILL_CREATED"]
    assert len(fill_events) == 3
    assert len({event.fill_id for event in fill_events}) == 3
    assert [event.event_time for event in fill_events] == sorted(
        event.event_time for event in fill_events
    )


def test_backtest_does_not_reuse_the_same_quote_for_a_later_partial_fill():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    quote_time = first + timedelta(minutes=1)
    later_clock_time = first + timedelta(minutes=2)
    signal = make_signal(first)
    assessment = make_assessment(signal)
    result = DeterministicBacktest(
        Decimal("10000"), CostModel(version="test"), max_fill_quantity=Decimal("4")
    ).run(
        (
            bar(first),
            bar(quote_time, "101"),
            bar(later_clock_time, "201", OTHER_INSTRUMENT),
        ),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert len(result.events) == 1
    assert result.events[0].bar.event_time == quote_time
    assert result.final_state.positions[UUID(INSTRUMENT)].quantity == Decimal("4")
    assert result.unfilled_order_ids == (result.events[0].result.order_id,)


def test_backtest_preserves_partially_filled_order_when_series_ends():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = make_signal(first)
    assessment = make_assessment(signal)
    result = DeterministicBacktest(
        Decimal("10000"), CostModel(version="test"), max_fill_quantity=Decimal("4")
    ).run(
        (bar(first), bar(first + timedelta(minutes=1), "101")),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert len(result.events) == 1
    assert result.events[0].result.fill.quantity == Decimal("4")
    assert result.final_state.positions[UUID(INSTRUMENT)].quantity == Decimal("4")
    assert result.unfilled_order_ids == (
        result.events[0].result.order_id,
    )


def test_backtest_rejects_non_positive_partial_fill_limit():
    with pytest.raises(ValueError, match="MAX_FILL_QUANTITY_MUST_BE_POSITIVE"):
        DeterministicBacktest(
            Decimal("10000"), CostModel(version="test"), max_fill_quantity=Decimal("0")
        )


@pytest.mark.parametrize(
    ("instrument_id", "quote_volume"),
    [
        (INSTRUMENT, Decimal("30")),
        (OTHER_INSTRUMENT, Decimal("50")),
    ],
    ids=("synthetic-india", "synthetic-us"),
)
def test_backtest_caps_each_fill_to_declared_bar_volume_participation(
    instrument_id, quote_volume
):
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = Signal(
        signal_id=UUID("44444444-4444-4444-4444-444444444444"),
        instrument_id=UUID(instrument_id),
        strategy_version="synthetic-test-only",
        decision_time=first,
        signal_type=SignalType.ENTRY,
        conviction=Decimal("0.5"),
        inputs_hash="8" * 64,
    )
    assessment = RiskAssessment(
        signal_id=signal.signal_id,
        decision=RiskDecision.APPROVE,
        reason_code="SYNTHETIC_TEST_APPROVED",
        approved_quantity=Decimal("10"),
    )
    decision_bar = bar(first, instrument_id=instrument_id)
    quote_bar = bar(first + timedelta(minutes=1), "101", instrument_id)
    quote_bar = quote_bar.model_copy(update={"volume": quote_volume})

    result = DeterministicBacktest(
        Decimal("10000"),
        CostModel(version="synthetic-test-only"),
        max_volume_participation=Decimal("0.1"),
    ).run(
        (decision_bar, quote_bar),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    expected_fill = min(Decimal("10"), quote_volume * Decimal("0.1"))
    assert len(result.events) == 1
    assert result.events[0].result.fill.quantity == expected_fill
    assert result.final_state.positions[UUID(instrument_id)].quantity == expected_fill
    assert result.unfilled_order_ids == (result.events[0].result.order_id,)


def test_backtest_does_not_invent_liquidity_for_zero_volume_quote():
    first = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    signal = make_signal(first)
    assessment = make_assessment(signal)
    zero_volume_quote = bar(first + timedelta(minutes=1), "101").model_copy(
        update={"volume": Decimal("0")}
    )

    result = DeterministicBacktest(
        Decimal("10000"),
        CostModel(version="synthetic-test-only"),
        max_volume_participation=Decimal("0.1"),
    ).run(
        (bar(first), zero_volume_quote),
        lambda context: signal if context.as_of == first else None,
        lambda _signal: assessment,
        OrderSide.BUY,
    )

    assert result.events == ()
    assert result.final_state.positions == {}
    assert len(result.unfilled_order_ids) == 1


@pytest.mark.parametrize(
    "value",
    [
        1,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("0"),
        Decimal("-0.1"),
        Decimal("1.01"),
    ],
)
def test_backtest_rejects_invalid_volume_participation(value):
    with pytest.raises((TypeError, ValueError), match="MAX_VOLUME_PARTICIPATION"):
        DeterministicBacktest(
            Decimal("10000"),
            CostModel(version="test"),
            max_volume_participation=value,
        )
