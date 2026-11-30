"""Deterministic point-in-time technical indicators over canonical market bars."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from itertools import pairwise

from hope.domain.market_data.models import MarketBar


@dataclass(frozen=True)
class TechnicalIndicatorConfig:
    rsi_period: int = 14
    ema_period: int = 20
    macd_fast_period: int = 12
    macd_slow_period: int = 26
    macd_signal_period: int = 9
    atr_period: int = 14
    momentum_period: int = 20

    def __post_init__(self) -> None:
        values = asdict(self)
        if any(type(value) is not int or value < 1 for value in values.values()):
            raise ValueError("TECHNICAL_INDICATOR_PERIOD_INVALID")
        if self.macd_fast_period >= self.macd_slow_period:
            raise ValueError("MACD_FAST_PERIOD_MUST_BE_SHORTER")


@dataclass(frozen=True)
class TechnicalIndicatorSnapshot:
    instrument_id: str
    event_time: datetime
    available_time: datetime
    close: Decimal
    ema: Decimal | None
    rsi: Decimal | None
    macd: Decimal | None
    macd_signal: Decimal | None
    macd_histogram: Decimal | None
    atr: Decimal | None
    momentum_return: Decimal | None
    input_count: int
    inputs_sha256: str


@dataclass
class _EmaState:
    period: int
    seed: list[Decimal]
    value: Decimal | None = None

    def update(self, observation: Decimal) -> Decimal | None:
        if self.value is None:
            self.seed.append(observation)
            if len(self.seed) < self.period:
                return None
            self.value = sum(self.seed, Decimal(0)) / Decimal(self.period)
            return self.value
        alpha = Decimal(2) / Decimal(self.period + 1)
        self.value = self.value + alpha * (observation - self.value)
        return self.value


def calculate_technical_indicators(
    bars: tuple[MarketBar, ...],
    *,
    config: TechnicalIndicatorConfig = TechnicalIndicatorConfig(),
) -> tuple[TechnicalIndicatorSnapshot, ...]:
    """Calculate a market-neutral indicator timeline without future observations.

    Bars must represent one instrument and be strictly ordered by event time,
    with non-decreasing availability and ingestion times. Each snapshot binds
    only the prefix available through that bar. Warm-up values are ``None``;
    they are never backfilled from future observations.
    """
    if type(bars) is not tuple or not bars:
        raise ValueError("TECHNICAL_INDICATOR_BARS_REQUIRED")
    if type(config) is not TechnicalIndicatorConfig:
        raise TypeError("TECHNICAL_INDICATOR_CONFIG_REQUIRED")
    if any(type(bar) is not MarketBar for bar in bars):
        raise TypeError("TECHNICAL_INDICATOR_MARKET_BAR_REQUIRED")

    instrument_id = bars[0].instrument_id
    for previous, current in pairwise(bars):
        if current.instrument_id != instrument_id:
            raise ValueError("TECHNICAL_INDICATOR_SINGLE_INSTRUMENT_REQUIRED")
        if current.event_time.astimezone(UTC) <= previous.event_time.astimezone(UTC):
            raise ValueError("TECHNICAL_INDICATOR_EVENT_TIME_NOT_STRICT")
        if current.available_time.astimezone(UTC) < previous.available_time.astimezone(
            UTC
        ):
            raise ValueError("TECHNICAL_INDICATOR_AVAILABILITY_REGRESSION")
        if current.ingestion_time.astimezone(UTC) < previous.ingestion_time.astimezone(
            UTC
        ):
            raise ValueError("TECHNICAL_INDICATOR_INGESTION_REGRESSION")
    if any(bar.instrument_id != instrument_id for bar in bars):
        raise ValueError("TECHNICAL_INDICATOR_SINGLE_INSTRUMENT_REQUIRED")

    digest = hashlib.sha256(
        json.dumps(asdict(config), sort_keys=True, separators=(",", ":")).encode()
    )
    ema = _EmaState(config.ema_period, [])
    macd_fast = _EmaState(config.macd_fast_period, [])
    macd_slow = _EmaState(config.macd_slow_period, [])
    macd_signal = _EmaState(config.macd_signal_period, [])
    previous_close: Decimal | None = None
    rsi_gains: list[Decimal] = []
    rsi_losses: list[Decimal] = []
    average_gain: Decimal | None = None
    average_loss: Decimal | None = None
    true_ranges: list[Decimal] = []
    atr: Decimal | None = None
    closes: list[Decimal] = []
    snapshots: list[TechnicalIndicatorSnapshot] = []

    with localcontext() as context:
        context.prec = 34
        for index, bar in enumerate(bars):
            digest.update(b"\n")
            digest.update(_canonical_bar(bar).encode())
            closes.append(bar.close)

            ema_value = ema.update(bar.close)
            fast_value = macd_fast.update(bar.close)
            slow_value = macd_slow.update(bar.close)
            macd_value = (
                None
                if fast_value is None or slow_value is None
                else fast_value - slow_value
            )
            signal_value = (
                None if macd_value is None else macd_signal.update(macd_value)
            )
            histogram = (
                None
                if macd_value is None or signal_value is None
                else macd_value - signal_value
            )

            if previous_close is not None:
                change = bar.close - previous_close
                gain = max(change, Decimal(0))
                loss = max(-change, Decimal(0))
                if average_gain is None or average_loss is None:
                    rsi_gains.append(gain)
                    rsi_losses.append(loss)
                    if len(rsi_gains) == config.rsi_period:
                        average_gain = sum(rsi_gains, Decimal(0)) / Decimal(
                            config.rsi_period
                        )
                        average_loss = sum(rsi_losses, Decimal(0)) / Decimal(
                            config.rsi_period
                        )
                else:
                    period = Decimal(config.rsi_period)
                    average_gain = (average_gain * (period - 1) + gain) / period
                    average_loss = (average_loss * (period - 1) + loss) / period
            rsi = _rsi(average_gain, average_loss)

            true_range = bar.high - bar.low
            if previous_close is not None:
                true_range = max(
                    true_range,
                    abs(bar.high - previous_close),
                    abs(bar.low - previous_close),
                )
            if atr is None:
                true_ranges.append(true_range)
                if len(true_ranges) == config.atr_period:
                    atr = sum(true_ranges, Decimal(0)) / Decimal(config.atr_period)
            else:
                period = Decimal(config.atr_period)
                atr = (atr * (period - 1) + true_range) / period

            momentum = None
            if index >= config.momentum_period:
                base = closes[index - config.momentum_period]
                momentum = (bar.close - base) / base

            snapshots.append(
                TechnicalIndicatorSnapshot(
                    instrument_id=instrument_id,
                    event_time=bar.event_time,
                    available_time=bar.available_time,
                    close=bar.close,
                    ema=ema_value,
                    rsi=rsi,
                    macd=macd_value,
                    macd_signal=signal_value,
                    macd_histogram=histogram,
                    atr=atr,
                    momentum_return=momentum,
                    input_count=index + 1,
                    inputs_sha256=digest.hexdigest(),
                )
            )
            previous_close = bar.close
    return tuple(snapshots)


def _rsi(
    average_gain: Decimal | None,
    average_loss: Decimal | None,
) -> Decimal | None:
    if average_gain is None or average_loss is None:
        return None
    if average_gain == 0 and average_loss == 0:
        return Decimal(50)
    if average_loss == 0:
        return Decimal(100)
    if average_gain == 0:
        return Decimal(0)
    relative_strength = average_gain / average_loss
    return Decimal(100) - Decimal(100) / (Decimal(1) + relative_strength)


def _canonical_bar(bar: MarketBar) -> str:
    values = {
        "available_time": bar.available_time.astimezone(UTC).isoformat(),
        "close": _canonical_decimal(bar.close),
        "effective_time": (
            None
            if bar.effective_time is None
            else bar.effective_time.astimezone(UTC).isoformat()
        ),
        "event_time": bar.event_time.astimezone(UTC).isoformat(),
        "high": _canonical_decimal(bar.high),
        "ingestion_time": bar.ingestion_time.astimezone(UTC).isoformat(),
        "instrument_id": bar.instrument_id,
        "low": _canonical_decimal(bar.low),
        "open": _canonical_decimal(bar.open),
        "volume": _canonical_decimal(bar.volume),
    }
    return json.dumps(
        values,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _canonical_decimal(value: Decimal) -> str:
    # Decimal.normalize() rounds under the active arithmetic context. Hash the
    # exact input digits, even when calculations intentionally use 34 digits.
    if value.is_zero():
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text
