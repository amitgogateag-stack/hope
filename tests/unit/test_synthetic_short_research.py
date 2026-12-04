from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from hope.application.backtests.order_actions import research_order_action
from hope.application.backtests.short_research import (
    SyntheticBorrowTerms,
    assess_synthetic_short_entry,
    stress_synthetic_short,
)
from hope.domain.execution.models import Environment, OrderSide
from hope.domain.portfolio.ledger import PositionState
from hope.domain.signal.models import SignalType
from hope.domain.strategy_family import ResearchMarket
from hope.domain.trading.kernel import OrderIntent

D = Decimal
NOW = datetime(2026, 12, 4, tzinfo=UTC)
INSTRUMENT = uuid4()


def terms(market):
    return SyntheticBorrowTerms(market, INSTRUMENT, NOW, NOW + timedelta(hours=1),
                                D(10), D(".365"), D(".5"), D(".3"))


@pytest.mark.parametrize("market", list(ResearchMarket))
def test_locate_and_collateral_boundaries(market):
    quote = terms(market)
    request = dict(market=market, instrument_id=INSTRUMENT, decision_at=NOW, quantity=D(10),
                   price=D(100), unencumbered_equity=D(502), entry_cost=D(2))
    result = assess_synthetic_short_entry(quote, **request)
    assert result.feasible and result.collateral_required == D(502)
    for change, reason in [
        ({"unencumbered_equity": D("501.99")}, "INSUFFICIENT_COLLATERAL"),
        ({"quantity": D(11)}, "INSUFFICIENT_BORROW_QUANTITY"),
        ({"decision_at": NOW - timedelta(microseconds=1)}, "BORROW_LOCATE_UNAVAILABLE"),
        ({"decision_at": quote.locate_expires_at}, "BORROW_LOCATE_UNAVAILABLE"),
        ({"instrument_id": uuid4()}, "BORROW_SCOPE_MISMATCH"),
        ({"market": next(item for item in ResearchMarket if item is not market)}, "BORROW_SCOPE_MISMATCH"),
    ]:
        result = assess_synthetic_short_entry(quote, **(request | change))
        assert not result.feasible and result.reason == reason


@pytest.mark.parametrize("market", list(ResearchMarket))
def test_adverse_gap_reports_borrow_cost_and_maintenance_shortfall(market):
    quote = terms(market)
    position = PositionState(INSTRUMENT, D(-10), D(100), D(0), D(2))
    result = stress_synthetic_short(position, quote, market=market,
                                    entry_equity_after_commission=D(500), stressed_mark=D(145),
                                    holding_period=timedelta(days=3), exit_cost=D(2))
    assert result.initial_notional == 1000
    assert result.stressed_notional == 1450
    assert result.mark_to_market_pnl == -450
    assert result.estimated_borrow_cost == 3
    assert result.remaining_equity == 45
    assert result.maintenance_required == 435
    assert result.maintenance_shortfall == 390
    with pytest.raises(ValueError, match="REQUIRES_SHORT_POSITION"):
        stress_synthetic_short(replace(position, quantity=D(0)), quote, market=market,
                               entry_equity_after_commission=D(500), stressed_mark=D(145),
                               holding_period=timedelta(days=3), exit_cost=D(2))


def test_research_action_never_classifies_an_operational_order():
    intent = OrderIntent(uuid4(), INSTRUMENT, OrderSide.SELL, D(1), Environment.PAPER, SignalType.ENTRY)
    with pytest.raises(ValueError, match="REQUIRES_SIMULATION_ENVIRONMENT"):
        research_order_action(intent)

@pytest.mark.parametrize("market", list(ResearchMarket))
def test_round_trip_charges_borrow_and_reconciles_exposure(market):
    result = run_study(market)
    assert result.simulation.final_state.cash == D(1081)
    assert result.adjusted_final_state.cash == D(1080)
    assert result.metrics.total_pnl == D(80)
    assert result.observations[-1].valuation.commissions == D(19)
    assert [point.borrow_charged for point in result.observations] == [0, 0, 1]
    assert [point.short_gross_exposure for point in result.observations] == [0, 1000, 0]
    assert [point.net_exposure for point in result.observations] == [0, -1000, 0]
    assert [point.initial_margin_required for point in result.observations] == [0, 500, 0]


def run_study(market, *, expires=timedelta(days=3), cash=D(1000), cover=True, terminal_price=D(90)):
    from hope.application.backtests.engine import DeterministicBacktest
    from hope.application.backtests.synthetic_short_study import run_synthetic_short_study
    from hope.application.market_data.calendar import MarketSessionCalendar
    from hope.domain.execution.simulator import CostModel
    from hope.domain.market_data.models import MarketBar
    from hope.domain.risk.models import RiskAssessment, RiskDecision
    from hope.domain.signal.models import Signal

    day = timedelta(days=1)
    clocks = tuple(NOW + index * day for index in range(3))
    bars = tuple(
        MarketBar(instrument_id=str(INSTRUMENT), event_time=clock, available_time=clock,
                  ingestion_time=clock, open=price, high=price, low=price, close=price, volume=100)
        for clock, price in zip(clocks, (D(100), D(100), terminal_price), strict=True)
    )
    signals = {
        clock: Signal(signal_id=uuid4(), instrument_id=INSTRUMENT, strategy_version="TEST",
                      decision_time=clock, signal_type=kind, conviction=D(".5"), inputs_hash="a" * 64)
        for clock, kind in zip(clocks, (SignalType.ENTRY, SignalType.EXIT) if cover else (SignalType.ENTRY,))
    }

    def risk(signal):
        return RiskAssessment(signal_id=signal.signal_id, decision=RiskDecision.APPROVE,
                              reason_code="TEST", approved_quantity=D(10))

    return run_synthetic_short_study(
        DeterministicBacktest(cash, CostModel("synthetic", commission_rate=D(".01"))),
        bars, lambda context: signals.get(context.as_of), risk, market=market,
        borrow_terms=(replace(terms(market), locate_expires_at=NOW + expires),),
        session_calendar=MarketSessionCalendar(((NOW, NOW + 3 * day),)), expected_interval=day,
    )


def test_study_refuses_expired_locate_and_insufficient_collateral():
    with pytest.raises(ValueError, match="BORROW_LOCATE_UNAVAILABLE"):
        run_study(ResearchMarket.USA, expires=timedelta(hours=1))
    with pytest.raises(ValueError, match="INSUFFICIENT_COLLATERAL"):
        run_study(ResearchMarket.INDIA, cash=D(509))


def test_short_squeeze_reports_maintenance_shortfall_without_fabricated_cover():
    result = run_study(ResearchMarket.USA, cash=D(600), cover=False, terminal_price=D(145))
    last = result.observations[-1]
    assert last.short_gross_exposure == 1450
    assert last.valuation.equity == 139
    assert last.maintenance_shortfall == 296
    assert result.adjusted_final_state.positions[INSTRUMENT].quantity == -10
    assert result.metrics.max_drawdown > 0
    assert len(result.simulation.events) == 1

@pytest.mark.parametrize("market", list(ResearchMarket))
def test_forced_cover_reuses_timing_and_liquidity_without_reversing_exposure(market):
    from hope.application.backtests.forced_cover_stress import replay_synthetic_forced_cover
    from hope.application.market_data.calendar import MarketSessionCalendar
    from hope.domain.execution.simulator import CostModel
    from hope.domain.market_data.models import MarketBar

    study = run_study(market, cash=D(600), cover=False, terminal_price=D(145))
    start = study.observations[-1].valuation.as_of
    minute = timedelta(minutes=1)
    calendar = MarketSessionCalendar(((start, start + 10 * minute),))

    def quote(offset, visible, price, volume):
        event, availability = start + minute * offset, start + minute * visible
        return MarketBar(instrument_id=str(INSTRUMENT), event_time=event, available_time=availability,
                         ingestion_time=availability, open=price, high=price, low=price, close=price,
                         volume=volume)

    quotes = (
        quote(0, 0, 145, 500),  # trigger bar cannot be used for execution
        quote(1, 1, 151, 500),  # latency excludes this bar
        quote(2, 4, 156, 500),  # arrives after a newer quote, cannot backfill
        quote(3, 3, 150, 6),    # only three units available at 50% participation
        quote(5, 6, 148, 20),   # later liquidity covers the remainder
    )

    def replay(through):
        return replay_synthetic_forced_cover(
            study, study.borrow_terms[0], quotes, observed_through=start + minute * through,
            execution_latency=2 * minute, max_volume_participation=D(".5"),
            session_calendar=calendar, costs=CostModel("adverse-cover", D(".01"), D(100)),
        )

    blocked = replay(2)
    assert blocked.status == "NO_EXECUTABLE_QUOTE"
    assert blocked.remaining_quantity == 10 and blocked.maintenance_shortfall > 0
    partial = replay(4)
    assert partial.status == "PARTIALLY_COVERED"
    assert partial.remaining_quantity == 7
    assert partial.fills[0].quantity == 3
    assert partial.fills[0].price == D("151.5")
    assert partial.fills[0].commission == D("4.545")
    assert partial.maintenance_shortfall > 0
    assert partial.fills[0].fill_time == start + 3 * minute

    full = replay(7)
    assert full.status == "COVERED"
    assert full.remaining_quantity == 0
    assert full.final_state.positions[INSTRUMENT].quantity == 0
    assert [fill.quantity for fill in full.fills] == [3, 7]
    assert full.fills[1].fill_time == start + 6 * minute
    assert full.fills[1].order_id == full.fills[0].order_id
    assert full.fills[1].fill_id != full.fills[0].fill_id
    assert full.maintenance_shortfall == 0
    assert full.equity_deficit == 0
    assert full.added_borrow_cost > partial.added_borrow_cost > 0
    assert full.end_equity == full.final_state.cash


@pytest.mark.parametrize("market", list(ResearchMarket))
def test_squeeze_persists_across_sessions_and_reports_deficit_after_cover(market):
    from hope.application.backtests.forced_cover_stress import replay_synthetic_forced_cover
    from hope.application.market_data.calendar import MarketSessionCalendar
    from hope.domain.execution.simulator import CostModel
    from hope.domain.market_data.models import MarketBar

    study = run_study(market, cash=D(600), cover=False, terminal_price=D(145))
    start = study.observations[-1].valuation.as_of
    minute = timedelta(minutes=1)
    calendar = MarketSessionCalendar(((start, start + 2 * minute), (start + 8 * minute, start + 10 * minute)))

    def quote(offset, price, volume):
        event = start + offset * minute
        return MarketBar(instrument_id=str(INSTRUMENT), event_time=event, available_time=event, ingestion_time=event,
                         open=price, high=price, low=price, close=price, volume=volume)

    first, out_of_session, reopening = quote(1, 200, 4), quote(4, 999, 1000), quote(8, 300, 30)

    def replay(quotes, through):
        return replay_synthetic_forced_cover(
            study, study.borrow_terms[0], quotes, observed_through=start + through * minute,
            execution_latency=timedelta(0), max_volume_participation=D(".5"),
            session_calendar=calendar, costs=CostModel("squeeze", D(".01"), D(100)),
        )

    partial = replay((first, out_of_session, reopening), 6)
    assert partial == replay((first,), 6)
    assert partial.remaining_quantity == 8 and partial.maintenance_shortfall > 0
    full = replay((first, out_of_session, reopening), 9)
    assert full.status == "COVERED" and full.remaining_quantity == 0
    assert [fill.quantity for fill in full.fills] == [2, 8]
    assert full.fills[-1].price == D(303)
    assert full.added_borrow_cost > partial.added_borrow_cost
    assert full.end_equity < 0 and full.equity_deficit == full.end_equity.copy_abs()
    assert full.maintenance_shortfall == 0


def test_forced_cover_rejects_replayed_quotes_and_missing_trigger():
    from hope.application.backtests.forced_cover_stress import replay_synthetic_forced_cover
    from hope.application.market_data.calendar import MarketSessionCalendar
    from hope.domain.execution.simulator import CostModel
    from hope.domain.market_data.models import MarketBar

    study = run_study(ResearchMarket.USA, cash=D(600), cover=False, terminal_price=D(145))
    start = study.observations[-1].valuation.as_of
    end = start + timedelta(minutes=1)
    quote = MarketBar(instrument_id=str(INSTRUMENT), event_time=end, available_time=end, ingestion_time=end,
                      open=145, high=145, low=145, close=145, volume=10)
    kwargs = dict(observed_through=end, execution_latency=timedelta(0), max_volume_participation=D(".5"),
                  session_calendar=MarketSessionCalendar(((start, end + timedelta(seconds=1)),)),
                  costs=CostModel("cover"))
    with pytest.raises(ValueError, match="QUOTE_ORDER_INVALID"):
        replay_synthetic_forced_cover(study, study.borrow_terms[0], (quote, quote), **kwargs)
    with pytest.raises(ValueError, match="POSITION_SCOPE_MISMATCH"):
        replay_synthetic_forced_cover(study, replace(study.borrow_terms[0], annual_borrow_rate=D(".1")), (quote,), **kwargs)
    no_breach = run_study(ResearchMarket.USA)
    with pytest.raises(ValueError, match="REQUIRES_OBSERVED_BREACH"):
        replay_synthetic_forced_cover(no_breach, no_breach.borrow_terms[0], (quote,), **kwargs)
