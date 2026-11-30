"""Deterministic point-in-time technical indicators for research and backtests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from hope.domain.market_data.models import MarketBar


@dataclass(frozen=True)
class TechnicalIndicatorSnapshot:
    instrument_id: str
    as_of: datetime
    latest_event_time: datetime
    bar_count: int
    ema: Decimal | None
    rsi: Decimal | None
    macd: Decimal | None
    macd_signal: Decimal | None
    macd_histogram: Decimal | None
    atr: Decimal | None
    momentum: Decimal | None


def _period(value: object, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"TECHNICAL_INDICATOR_{name}_PERIOD_INVALID")
    return value


def _pit_bars(
    bars: tuple[MarketBar, ...],
    *,
    as_of: datetime,
) -> tuple[MarketBar, ...]:
    if type(bars) is not tuple or any(type(bar) is not MarketBar for bar in bars):
        raise TypeError("TECHNICAL_INDICATOR_BARS_REQUIRE_TUPLE")
    if type(as_of) is not datetime or as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("TECHNICAL_INDICATOR_AS_OF_REQUIRES_AWARE_TIMESTAMP")
    as_of = as_of.astimezone(UTC)
    available = tuple(
        sorted(
            (
                bar
                for bar in bars
                if bar.available_time.astimezone(UTC) <= as_of
            ),
            key=lambda bar: (
                bar.event_time.astimezone(UTC),
                bar.available_time.astimezone(UTC),
                bar.ingestion_time.astimezone(UTC),
            ),
        )
    )
    if not available:
        raise ValueError("TECHNICAL_INDICATOR_NO_PIT_BARS")
    instrument_ids = {bar.instrument_id for bar in available}
    if len(instrument_ids) != 1:
        raise ValueError("TECHNICAL_INDICATOR_MIXED_INSTRUMENTS")
    event_times = tuple(bar.event_time.astimezone(UTC) for bar in available)
    if len(set(event_times)) != len(event_times):
        raise ValueError("TECHNICAL_INDICATOR_DUPLICATE_EVENT_TIME")
    return available


def _ema_series(values: tuple[Decimal, ...], period: int) -> tuple[Decimal, ...]:
    if len(values) < period:
        return ()
    period_decimal = Decimal(period)
    alpha = Decimal(2) / (period_decimal + Decimal(1))
    current = sum(values[:period], Decimal(0)) / period_decimal
    output = [current]
    for value in values[period:]:
        current = value * alpha + current * (Decimal(1) - alpha)
        output.append(current)
    return tuple(output)


def exponential_moving_average(
    closes: tuple[Decimal, ...],
    period: int,
) -> Decimal | None:
    period = _period(period, "EMA")
    series = _ema_series(closes, period)
    return series[-1] if series else None


def relative_strength_index(
    closes: tuple[Decimal, ...],
    period: int = 14,
) -> Decimal | None:
    period = _period(period, "RSI")
    if len(closes) <= period:
        return None
    changes = tuple(current - previous for previous, current in zip(closes, closes[1:]))
    gains = tuple(max(change, Decimal(0)) for change in changes)
    losses = tuple(max(-change, Decimal(0)) for change in changes)
    divisor = Decimal(period)
    average_gain = sum(gains[:period], Decimal(0)) / divisor
    average_loss = sum(losses[:period], Decimal(0)) / divisor
    for gain, loss in zip(gains[period:], losses[period:]):
        average_gain = (average_gain * (divisor - 1) + gain) / divisor
        average_loss = (average_loss * (divisor - 1) + loss) / divisor
    if average_loss == 0:
        return Decimal(100) if average_gain > 0 else Decimal(50)
    if average_gain == 0:
        return Decimal(0)
    relative_strength = average_gain / average_loss
    return Decimal(100) - Decimal(100) / (Decimal(1) + relative_strength)


def average_true_range(
    bars: tuple[MarketBar, ...],
    period: int = 14,
) -> Decimal | None:
    period = _period(period, "ATR")
    if len(bars) < period:
        return None
    true_ranges: list[Decimal] = []
    previous_close: Decimal | None = None
    for bar in bars:
        candidates = [bar.high - bar.low]
        if previous_close is not None:
            candidates.extend(
                (abs(bar.high - previous_close), abs(bar.low - previous_close))
            )
        true_ranges.append(max(candidates))
        previous_close = bar.close
    divisor = Decimal(period)
    current = sum(true_ranges[:period], Decimal(0)) / divisor
    for true_range in true_ranges[period:]:
        current = (current * (divisor - 1) + true_range) / divisor
    return current


def moving_average_convergence_divergence(
    closes: tuple[Decimal, ...],
    *,
    fast_period: int = 12,
    slow_period: int = 26,
    signal_period: int = 9,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    fast_period = _period(fast_period, "MACD_FAST")
    slow_period = _period(slow_period, "MACD_SLOW")
    signal_period = _period(signal_period, "MACD_SIGNAL")
    if fast_period >= slow_period:
        raise ValueError("TECHNICAL_INDICATOR_MACD_PERIOD_ORDER_INVALID")
    if len(closes) < slow_period:
        return None, None, None
    fast = _ema_series(closes, fast_period)
    slow = _ema_series(closes, slow_period)
    fast_offset = slow_period - fast_period
    macd_series = tuple(
        fast[index + fast_offset] - slow_value
        for index, slow_value in enumerate(slow)
    )
    macd = macd_series[-1]
    signal_series = _ema_series(macd_series, signal_period)
    if not signal_series:
        return macd, None, None
    signal = signal_series[-1]
    return macd, signal, macd - signal


def close_momentum(
    closes: tuple[Decimal, ...],
    period: int = 20,
) -> Decimal | None:
    period = _period(period, "MOMENTUM")
    if len(closes) <= period:
        return None
    return closes[-1] / closes[-period - 1] - Decimal(1)


def technical_indicator_snapshot(
    bars: tuple[MarketBar, ...],
    *,
    as_of: datetime,
    ema_period: int = 20,
    rsi_period: int = 14,
    atr_period: int = 14,
    momentum_period: int = 20,
    macd_fast_period: int = 12,
    macd_slow_period: int = 26,
    macd_signal_period: int = 9,
) -> TechnicalIndicatorSnapshot:
    pit_bars = _pit_bars(bars, as_of=as_of)
    closes = tuple(bar.close for bar in pit_bars)
    macd, signal, histogram = moving_average_convergence_divergence(
        closes,
        fast_period=macd_fast_period,
        slow_period=macd_slow_period,
        signal_period=macd_signal_period,
    )
    return TechnicalIndicatorSnapshot(
        instrument_id=pit_bars[0].instrument_id,
        as_of=as_of.astimezone(UTC),
        latest_event_time=pit_bars[-1].event_time.astimezone(UTC),
        bar_count=len(pit_bars),
        ema=exponential_moving_average(closes, ema_period),
        rsi=relative_strength_index(closes, rsi_period),
        macd=macd,
        macd_signal=signal,
        macd_histogram=histogram,
        atr=average_true_range(pit_bars, atr_period),
        momentum=close_momentum(closes, momentum_period),
    )
