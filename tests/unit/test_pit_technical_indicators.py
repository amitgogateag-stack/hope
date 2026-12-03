from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from hope.application.market_data.indicators import technical_indicator_snapshot
from hope.domain.market_data.models import MarketBar

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _bars(
    instrument_id: str,
    closes: tuple[Decimal, ...],
) -> tuple[MarketBar, ...]:
    bars: list[MarketBar] = []
    for index, close in enumerate(closes):
        event_time = T0 + timedelta(days=index)
        bars.append(
            MarketBar(
                instrument_id=instrument_id,
                event_time=event_time,
                available_time=event_time + timedelta(hours=1),
                ingestion_time=event_time + timedelta(hours=2),
                open=close,
                high=close + 1,
                low=close - 1,
                close=close,
                volume=Decimal(1000 + index),
            )
        )
    return tuple(bars)


@pytest.mark.parametrize("instrument_id", ["INDIA:INFY", "USA:AAPL"])
def test_constant_series_has_identical_defined_indicators_for_both_markets(
    instrument_id,
):
    bars = _bars(instrument_id, (Decimal(100),) * 40)
    snapshot = technical_indicator_snapshot(
        bars,
        as_of=bars[-1].ingestion_time,
    )

    assert snapshot.instrument_id == instrument_id
    assert snapshot.bar_count == 40
    assert snapshot.ema == Decimal(100)
    assert snapshot.rsi == Decimal(50)
    assert snapshot.macd == Decimal(0)
    assert snapshot.macd_signal == Decimal(0)
    assert snapshot.macd_histogram == Decimal(0)
    assert snapshot.atr == Decimal(2)
    assert snapshot.momentum == Decimal(0)


def test_uptrend_uses_wilder_rsi_and_positive_momentum():
    closes = tuple(Decimal(100 + index) for index in range(40))
    bars = _bars("INDIA:INFY", closes)
    snapshot = technical_indicator_snapshot(
        bars,
        as_of=bars[-1].ingestion_time,
    )

    assert snapshot.rsi == Decimal(100)
    with localcontext() as context:
        context.prec = 34
        assert snapshot.momentum == Decimal(20) / Decimal(119)
    assert snapshot.ema == Decimal("129.5")
    assert snapshot.macd is not None and snapshot.macd > 0
    assert snapshot.macd_signal is not None
    assert snapshot.macd_histogram is not None


def test_future_available_bar_cannot_change_point_in_time_indicators():
    bars = _bars("USA:AAPL", tuple(Decimal(100 + index) for index in range(40)))
    as_of = bars[-1].ingestion_time
    future = MarketBar(
        instrument_id="USA:AAPL",
        event_time=as_of + timedelta(days=1),
        available_time=as_of + timedelta(days=2),
        ingestion_time=as_of + timedelta(days=2, hours=1),
        open=Decimal(10000),
        high=Decimal(10001),
        low=Decimal(9999),
        close=Decimal(10000),
        volume=Decimal(1),
    )

    expected = technical_indicator_snapshot(bars, as_of=as_of)
    actual = technical_indicator_snapshot(bars + (future,), as_of=as_of)

    assert actual == expected


def test_short_history_reports_each_unavailable_indicator_explicitly():
    bars = _bars("INDIA:INFY", (Decimal(100), Decimal(101)))
    snapshot = technical_indicator_snapshot(
        bars,
        as_of=bars[-1].ingestion_time,
    )

    assert snapshot.ema is None
    assert snapshot.rsi is None
    assert snapshot.macd is None
    assert snapshot.macd_signal is None
    assert snapshot.macd_histogram is None
    assert snapshot.atr is None
    assert snapshot.momentum is None


def test_mixed_instruments_and_duplicate_events_fail_closed():
    india = _bars("INDIA:INFY", (Decimal(100), Decimal(101)))
    usa = _bars("USA:AAPL", (Decimal(100), Decimal(101)))

    with pytest.raises(ValueError, match="MIXED_INSTRUMENTS"):
        technical_indicator_snapshot(
            india + (usa[-1],),
            as_of=usa[-1].ingestion_time,
        )
    with pytest.raises(ValueError, match="DUPLICATE_EVENT_TIME"):
        technical_indicator_snapshot(
            india + (india[-1],),
            as_of=india[-1].ingestion_time,
        )


def test_invalid_periods_and_macd_order_fail_closed():
    bars = _bars("USA:AAPL", tuple(Decimal(100 + index) for index in range(40)))
    with pytest.raises(ValueError, match="EMA_PERIOD_INVALID"):
        technical_indicator_snapshot(
            bars,
            as_of=bars[-1].ingestion_time,
            ema_period=0,
        )
    with pytest.raises(ValueError, match="MACD_PERIOD_ORDER_INVALID"):
        technical_indicator_snapshot(
            bars,
            as_of=bars[-1].ingestion_time,
            macd_fast_period=26,
            macd_slow_period=12,
        )


@pytest.mark.parametrize("instrument_id", ["INDIA:INFY", "USA:AAPL"])
def test_available_but_not_ingested_bar_cannot_enter_research(instrument_id):
    bars = _bars(instrument_id, tuple(Decimal(100 + i) for i in range(40)))
    as_of = bars[-1].available_time
    expected = technical_indicator_snapshot(bars[:-1], as_of=as_of)
    assert technical_indicator_snapshot(bars, as_of=as_of) == expected


@pytest.mark.parametrize("instrument_id", ["INDIA:INFY", "USA:AAPL"])
def test_future_effective_bar_cannot_enter_research(instrument_id):
    bars = _bars(instrument_id, tuple(Decimal(100 + i) for i in range(40)))
    as_of = bars[-1].ingestion_time
    delayed = bars[-1].model_copy(update={"effective_time": as_of + timedelta(days=1)})
    assert technical_indicator_snapshot(bars[:-1] + (delayed,), as_of=as_of) == (
        technical_indicator_snapshot(bars[:-1], as_of=as_of)
    )


def test_prefix_digest_preserves_decimal_digits_beyond_calculation_precision():
    left = _bars("INDIA:INFY", (Decimal("100.000000000000000000000000000000000001"),))
    right = _bars("INDIA:INFY", (Decimal("100.000000000000000000000000000000000002"),))
    as_of = left[0].ingestion_time
    assert technical_indicator_snapshot(left, as_of=as_of).inputs_sha256 != (
        technical_indicator_snapshot(right, as_of=as_of).inputs_sha256
    )
