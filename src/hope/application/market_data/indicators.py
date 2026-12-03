"""Deterministic point-in-time technical indicators for research and backtests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from hope.application.market_data.technical_indicators import (
    TechnicalIndicatorConfig,
    calculate_technical_indicators,
)
from hope.domain.market_data.context import build_pit_market_context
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
    inputs_sha256: str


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
    available = build_pit_market_context(bars, as_of).bars
    if not available:
        raise ValueError("TECHNICAL_INDICATOR_NO_PIT_BARS")
    instrument_ids = {bar.instrument_id for bar in available}
    if len(instrument_ids) != 1:
        raise ValueError("TECHNICAL_INDICATOR_MIXED_INSTRUMENTS")
    event_times = tuple(bar.event_time.astimezone(UTC) for bar in available)
    if len(set(event_times)) != len(event_times):
        raise ValueError("TECHNICAL_INDICATOR_DUPLICATE_EVENT_TIME")
    return available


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
    for name, period in (
        ("EMA", ema_period),
        ("RSI", rsi_period),
        ("ATR", atr_period),
        ("MOMENTUM", momentum_period),
        ("MACD_FAST", macd_fast_period),
        ("MACD_SLOW", macd_slow_period),
        ("MACD_SIGNAL", macd_signal_period),
    ):
        _period(period, name)
    if macd_fast_period >= macd_slow_period:
        raise ValueError("TECHNICAL_INDICATOR_MACD_PERIOD_ORDER_INVALID")
    latest = calculate_technical_indicators(
        pit_bars,
        config=TechnicalIndicatorConfig(
            ema_period=ema_period,
            rsi_period=rsi_period,
            atr_period=atr_period,
            momentum_period=momentum_period,
            macd_fast_period=macd_fast_period,
            macd_slow_period=macd_slow_period,
            macd_signal_period=macd_signal_period,
        ),
    )[-1]
    return TechnicalIndicatorSnapshot(
        instrument_id=latest.instrument_id,
        as_of=as_of.astimezone(UTC),
        latest_event_time=latest.event_time.astimezone(UTC),
        bar_count=latest.input_count,
        ema=latest.ema,
        rsi=latest.rsi,
        macd=latest.macd,
        macd_signal=latest.macd_signal,
        macd_histogram=latest.macd_histogram,
        atr=latest.atr,
        momentum=latest.momentum_return,
        inputs_sha256=latest.inputs_sha256,
    )
