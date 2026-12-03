import runpy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from hope.domain.market_data.models import MarketBar
from hope.domain.risk.portfolio import PortfolioRiskLimits

recipe = runpy.run_path(
    str(Path(__file__).parents[1] / "integration" / "synthetic_research_recipe.py")
)


@pytest.mark.parametrize(
    "market,hour,instrument",
    [
        ("INDIA", 5, "11111111-1111-1111-1111-111111111111"),
        ("USA", 15, "22222222-2222-2222-2222-222222222222"),
    ],
)
def test_synthetic_recipe_uses_costed_risk_checked_chronological_fills(
    market, hour, instrument
):
    start = datetime(2025, 9, 15, hour, tzinfo=UTC) - timedelta(minutes=40)
    bars = tuple(
        MarketBar(
            instrument_id=instrument,
            event_time=start + timedelta(minutes=i),
            available_time=start + timedelta(minutes=i),
            ingestion_time=start + timedelta(minutes=i),
            open="100",
            high="101",
            low="99",
            close="100",
            volume="1000",
        )
        for i in range(41)
    )
    first = recipe["run_costed_research"](bars)
    repeated = recipe["run_costed_research"](bars)
    assert first == repeated
    assert len(first.decisions) == len(first.events) == 1
    assert first.final_state.cash == Decimal("799.75996")
    assert first.valuations[-1].equity == Decimal("999.75996")
    assert first.valuations[-1].commissions == Decimal("0.20004")

    thin = recipe["run_costed_research"](
        tuple(bar.model_copy(update={"volume": Decimal("5")}) for bar in bars)
    )
    assert [event.result.fill.quantity for event in thin.events] == [
        Decimal("0.5"),
        Decimal("0.5"),
        Decimal("0.5"),
        Decimal("0.5"),
    ]
    assert thin.unfilled_order_ids == ()
    assert thin.final_state.positions == first.final_state.positions

    zero_volume = recipe["run_costed_research"](
        tuple(bar.model_copy(update={"volume": Decimal("0")}) for bar in bars)
    )
    assert zero_volume.events == ()
    assert zero_volume.final_state.positions == {}
    assert len(zero_volume.unfilled_order_ids) == 1

    for training_count, end in ((34, 38), (38, 41)):
        out_of_sample = recipe["run_costed_research"](
            bars[:end],
            minimum_decision_time=bars[training_count].event_time,
        )
        assert len(out_of_sample.decisions) == len(out_of_sample.events) == 1
        assert (
            out_of_sample.decisions[0].decision_time >= bars[training_count].event_time
        )
        assert out_of_sample.metrics.total_return < 0

    no_trade = recipe["run_costed_research"](bars, emit=False)
    blocked = recipe["run_costed_research"](
        bars,
        risk_limits=PortfolioRiskLimits(
            max_position_notional=Decimal(50),
            max_gross_exposure=Decimal(1000),
            max_open_positions=5,
        ),
    )
    for rejected in (no_trade, blocked):
        assert not rejected.events
        assert rejected.final_state.cash == Decimal(1000)
        assert rejected.final_state.positions == {}
