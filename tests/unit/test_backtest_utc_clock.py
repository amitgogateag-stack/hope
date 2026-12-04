from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from hope.application.backtests.engine import DeterministicBacktest
from hope.application.backtests.analytics import calculate_metrics
from hope.domain.execution.models import OrderSide
from hope.domain.execution.simulator import CostModel
from hope.domain.market_data.models import MarketBar
from hope.domain.risk.models import RiskAssessment, RiskDecision
from hope.domain.signal.models import Signal, SignalType
from hope.domain.portfolio.ledger import PortfolioLedger
from hope.domain.portfolio.valuation import value_portfolio


INSTRUMENT = UUID(int=1)


def at(minute, fold):
    return datetime(2026, 11, 1, 1, minute, fold=fold, tzinfo=ZoneInfo("America/New_York"))


def bar(event, available=None):
    available = event if available is None else available
    return MarketBar(instrument_id=str(INSTRUMENT), event_time=event,
                     available_time=available, ingestion_time=available,
                     open=100, high=101, low=99, close=100, volume=10)


def signal(decision):
    return Signal(signal_id=UUID(int=2), instrument_id=INSTRUMENT, strategy_version="fixture",
                  decision_time=decision, signal_type=SignalType.ENTRY,
                  conviction=Decimal("0.5"), inputs_hash="a" * 64)


def engine(**kwargs):
    return DeterministicBacktest(Decimal("10000"), CostModel("fixture"), **kwargs)


@pytest.mark.parametrize("times", [(at(15, 0), at(15, 1)), (at(45, 0), at(15, 1))])
def test_distinct_utc_bar_instants_each_drive_one_strategy_clock(times):
    bars = tuple(bar(t) for t in times)
    seen = []

    def strategy(context):
        seen.append((context.as_of.astimezone(UTC), tuple(context.bars)))
        return None

    result = engine().run(bars, strategy, lambda _: pytest.fail("unexpected risk"), OrderSide.BUY)
    assert [t for t, _ in seen] == [t.astimezone(UTC) for t in times]
    assert [len(visible) for _, visible in seen] == [1, 2]
    assert seen[-1][1] == bars
    assert [v.as_of.astimezone(UTC) for v in result.valuations] == [t.astimezone(UTC) for t in times]


def test_repeated_hour_later_bar_can_fill_pending_order_once():
    first, second = at(15, 0), at(15, 1)
    entry = signal(first)
    approved = RiskAssessment(signal_id=entry.signal_id, decision=RiskDecision.APPROVE,
                              reason_code="FIXTURE", approved_quantity=Decimal("1"))
    result = engine(execution_latency=timedelta(minutes=30)).run(
        (bar(first), bar(second)),
        lambda context: entry if context.as_of.astimezone(UTC) == first.astimezone(UTC) else None,
        lambda _: approved, OrderSide.BUY,
    )
    assert len(result.events) == 1
    assert result.events[0].result.fill.fill_time.astimezone(UTC) == second.astimezone(UTC)
    assert result.final_state.cash == Decimal("9900")
    assert result.unfilled_order_ids == ()


def test_signal_cannot_use_information_from_later_repeated_hour():
    with pytest.raises(ValueError, match="SIGNAL_USES_UNAVAILABLE_INFORMATION"):
        signal(at(45, 0)).assert_point_in_time(at(15, 1))


def test_signal_accepts_information_from_earlier_repeated_hour():
    signal(at(15, 1)).assert_point_in_time(at(45, 0))


def test_metrics_reject_reversed_instants_despite_increasing_wall_time():
    ledger = PortfolioLedger(Decimal("10000"))
    valuations = tuple(value_portfolio(ledger, {}, time) for time in (at(15, 1), at(45, 0)))
    with pytest.raises(ValueError, match="VALUATIONS_MUST_BE_NON_DECREASING"):
        calculate_metrics(valuations)


def test_distinct_repeated_hour_quotes_visible_together_fill_each_once():
    decision, visible = at(0, 0), at(30, 1)
    entry = signal(decision)
    approved = RiskAssessment(signal_id=entry.signal_id, decision=RiskDecision.APPROVE,
                              reason_code="FIXTURE", approved_quantity=Decimal("2"))
    bars = (bar(decision), bar(at(15, 0), visible), bar(at(15, 1), visible))
    result = engine(max_fill_quantity=Decimal("1")).run(
        bars,
        lambda context: entry if context.as_of.astimezone(UTC) == decision.astimezone(UTC) else None,
        lambda _: approved, OrderSide.BUY,
    )
    assert [event.bar.event_time.astimezone(UTC) for event in result.events] == [
        at(15, 0).astimezone(UTC), at(15, 1).astimezone(UTC),
    ]
    assert all(event.result.fill.fill_time.astimezone(UTC) == visible.astimezone(UTC) for event in result.events)
    assert len({event.result.fill.fill_id for event in result.events}) == 2
    assert result.final_state.cash == Decimal("9800")
    assert result.unfilled_order_ids == ()


def test_backtest_rejects_later_fold_signal_before_risk_callback():
    with pytest.raises(ValueError, match="SIGNAL_DECISION_AFTER_CONTEXT"):
        engine().run((bar(at(45, 0)),), lambda _: signal(at(15, 1)),
                     lambda _: pytest.fail("future signal reached risk"), OrderSide.BUY)
