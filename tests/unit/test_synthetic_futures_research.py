from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from hope.application.backtests.futures_research import (
    SyntheticFuturesContract,
    SyntheticFuturesPosition,
    SyntheticFuturesPrice,
    SyntheticSettlement,
    apply_synthetic_futures_settlement,
    roll_synthetic_futures,
)
from hope.domain.strategy_family import ResearchMarket

D = Decimal
NOW = datetime(2026, 12, 4, tzinfo=UTC)
DAY = timedelta(days=1)


def contract(market, currency, expiry=5, product="INDEX"):
    return SyntheticFuturesContract(market, product, f"SYNTH-{expiry}", currency, D(10),
                                    NOW - DAY, NOW + expiry * DAY, NOW + expiry * DAY,
                                    SyntheticSettlement.CASH, D(250), D(100))


@pytest.mark.parametrize(("market", "currency"), [(ResearchMarket.INDIA, "INR"), (ResearchMarket.USA, "USD")])
def test_futures_mark_to_market_rebases_without_double_counting_long_short_or_expiry(market, currency):
    spec = contract(market, currency)
    for quantity in (-2, 2):
        initial = SyntheticFuturesPosition(spec, quantity, D(100), D(1000), NOW)
        mark = SyntheticFuturesPrice(spec, D(110), NOW + DAY, NOW + DAY)
        first = apply_synthetic_futures_settlement(initial, mark, evaluated_at=NOW + DAY)
        assert (first.variation, first.position.basis) == (quantity * 100, 110)
        second_mark = SyntheticFuturesPrice(spec, D(103), NOW + 2 * DAY, NOW + 2 * DAY)
        second = apply_synthetic_futures_settlement(first.position, second_mark, evaluated_at=NOW + 2 * DAY)
        assert second.variation == quantity * -70
        assert second.position.cash == 1000 + quantity * 30
        final_mark = SyntheticFuturesPrice(spec, D(105), spec.final_mark_at, spec.final_mark_at + DAY)
        with pytest.raises(ValueError, match="UNAVAILABLE"):
            apply_synthetic_futures_settlement(second.position, final_mark, evaluated_at=spec.final_mark_at)
        final = apply_synthetic_futures_settlement(second.position, final_mark, evaluated_at=spec.final_mark_at + DAY)
        assert final.final and final.position.quantity == 0
        assert final.position.cash == 1000 + quantity * 50
        with pytest.raises(ValueError, match="MARK_SCOPE_MISMATCH"):
            apply_synthetic_futures_settlement(final.position, final_mark, evaluated_at=spec.final_mark_at + DAY)


def test_roll_uses_distinct_legs_and_does_not_count_the_new_contract_price_gap_as_pnl():
    old, new = (contract(ResearchMarket.USA, "USD", expiry=expiry) for expiry in (5, 35))
    start = SyntheticFuturesPosition(old, -2, D(100), D(1000), NOW)
    timing = NOW + DAY
    close = SyntheticFuturesPrice(old, D(105), timing, timing)
    opened = SyntheticFuturesPrice(new, D(130), timing, timing)
    result = roll_synthetic_futures(start, close, opened, executed_at=timing, transaction_cost=D(8))
    assert result.closed.quantity == 0 and result.reopened.quantity == -2
    assert (result.realized_variation, result.reopened.basis, result.reopened.cash) == (-100, 130, 892)
    for bad_contract in (contract(ResearchMarket.INDIA, "INR", expiry=35), replace(new, product="OTHER")):
        with pytest.raises(ValueError, match="SCOPE_INVALID"):
            roll_synthetic_futures(start, close, replace(opened, contract=bad_contract), executed_at=timing, transaction_cost=D(8))
    with pytest.raises(ValueError, match="LEG_UNAVAILABLE"):
        roll_synthetic_futures(start, close, replace(opened, available_at=timing + DAY), executed_at=timing, transaction_cost=D(8))
    with pytest.raises(ValueError, match="COLLATERAL_INSUFFICIENT"):
        roll_synthetic_futures(replace(start, cash=D(607)), close, opened, executed_at=timing, transaction_cost=D(8))


def test_delivery_contract_and_margin_shortfall_remain_explicit():
    spec = replace(contract(ResearchMarket.INDIA, "INR"), settlement=SyntheticSettlement.DELIVERY_UNSUPPORTED)
    short = SyntheticFuturesPosition(spec, -2, D(100), D(300), NOW)
    mark = SyntheticFuturesPrice(spec, D(108), NOW + DAY, NOW + DAY)
    outcome = apply_synthetic_futures_settlement(short, mark, evaluated_at=NOW + DAY)
    assert outcome.maintenance_shortfall == 60 and outcome.position.quantity == -2
    next_mark = SyntheticFuturesPrice(spec, D(109), NOW + 2 * DAY, NOW + 2 * DAY)
    later_state = apply_synthetic_futures_settlement(short, mark, evaluated_at=NOW + 3 * DAY).position
    with pytest.raises(ValueError, match="MARK_REPLAY_OR_UNAVAILABLE"):
        apply_synthetic_futures_settlement(later_state, next_mark, evaluated_at=NOW + 2 * DAY)
    final = SyntheticFuturesPrice(spec, D(110), spec.final_mark_at, spec.final_mark_at)
    with pytest.raises(ValueError, match="DELIVERY_UNSUPPORTED"):
        apply_synthetic_futures_settlement(outcome.position, final, evaluated_at=spec.final_mark_at)


@pytest.mark.parametrize(("market", "currency"), [(ResearchMarket.INDIA, "INR"), (ResearchMarket.USA, "USD")])
def test_futures_expiry_gap_preserves_cash_deficit_without_open_margin(market, currency):
    base = contract(market, currency)
    spec = replace(base, final_mark_at=base.last_trade_at + DAY)
    short = SyntheticFuturesPosition(spec, -2, D(100), D(300), NOW)
    mark = SyntheticFuturesPrice(spec, D(125), NOW + DAY, NOW + DAY)
    open_result = apply_synthetic_futures_settlement(short, mark, evaluated_at=NOW + DAY)
    assert open_result.cash_deficit == 200 and open_result.maintenance_shortfall == 400
    assert open_result.position.quantity == -2
    final = SyntheticFuturesPrice(spec, D(135), spec.final_mark_at, spec.final_mark_at + DAY)
    result = apply_synthetic_futures_settlement(open_result.position, final, evaluated_at=final.available_at)
    assert result.final and result.position.quantity == 0
    assert result.position.cash == -400 and result.cash_deficit == 400
    assert result.maintenance_shortfall == 0
    with pytest.raises(ValueError, match="STATE_OUTSIDE_CONTRACT"):
        SyntheticFuturesPosition(spec, -2, D(100), D(300), spec.final_mark_at)
    with pytest.raises(ValueError, match="STATE_OUTSIDE_CONTRACT"):
        SyntheticFuturesPosition(spec, 2, D(100), D(300), spec.listed_at - DAY)
