"""Research-only VWAP estimate from completed, point-in-time OHLCV bars."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, localcontext
from fractions import Fraction

from hope.application.market_data.calendar import MarketSessionCalendar
from hope.domain.market_data.context import build_pit_market_context
from hope.domain.market_data.models import MarketBar


@dataclass(frozen=True)
class SessionVwap:
    instrument_id: str
    latest_bar_close: datetime
    bar_count: int
    volume: Decimal
    estimated_vwap: Decimal | None


def session_vwap(
    bars: tuple[MarketBar, ...],
    *,
    session_open: datetime,
    session_close: datetime,
    as_of: datetime,
    interval: timedelta,
    max_staleness: timedelta,
) -> SessionVwap:
    """Weight each bar's (high + low + close) / 3 by its volume.

    Event timestamps denote bar opens on the declared session grid. Only
    complete bars visible at the decision time contribute. Missing, duplicate
    or off-grid bars fail closed. Zero total volume yields no estimate. The
    result is an OHLCV approximation and carries no strategy authority.
    """
    visible, latest_close = _completed_session_bars(
        bars, session_open=session_open, session_close=session_close, as_of=as_of,
        interval=interval, max_staleness=max_staleness,
    )
    with localcontext(Context(prec=34)):
        volume = sum((bar.volume for bar in visible), Decimal(0))
        weighted = sum(
            ((bar.high + bar.low + bar.close) * bar.volume for bar in visible),
            Decimal(0),
        )
        estimate = weighted / (Decimal(3) * volume) if volume else None
    return SessionVwap(visible[0].instrument_id, latest_close, len(visible), volume, estimate)


def _completed_session_bars(
    bars: tuple[MarketBar, ...],
    *,
    session_open: datetime,
    session_close: datetime,
    as_of: datetime,
    interval: timedelta,
    max_staleness: timedelta,
) -> tuple[tuple[MarketBar, ...], datetime]:
    calendar = MarketSessionCalendar(((session_open, session_close),))
    start, end = calendar.sessions[0]
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("VWAP_DECISION_TIME_MUST_BE_AWARE")
    if interval <= timedelta(0) or (end - start) % interval:
        raise ValueError("VWAP_INTERVAL_MUST_DIVIDE_SESSION")
    if max_staleness < timedelta(0):
        raise ValueError("VWAP_STALENESS_MUST_BE_NONNEGATIVE")
    decision = as_of.astimezone(UTC)
    cutoff = min(decision, end)
    if cutoff - start < interval:
        raise ValueError("VWAP_NO_COMPLETED_BARS")

    last_open = cutoff - interval
    expected_count = (cutoff - start) // interval
    visible = build_pit_market_context(
        tuple(bar for bar in bars if start <= bar.event_time.astimezone(UTC) <= last_open),
        decision,
    ).bars
    if len(visible) != expected_count or any(
        bar.event_time.astimezone(UTC) != start + index * interval
        for index, bar in enumerate(visible)
    ):
        raise ValueError("VWAP_INCOMPLETE_OR_INVALID_BAR_GRID")
    instruments = {bar.instrument_id for bar in visible}
    if len(instruments) != 1:
        raise ValueError("VWAP_REQUIRES_ONE_INSTRUMENT")
    latest_close = start + expected_count * interval
    if decision - latest_close > max_staleness:
        raise ValueError("VWAP_STALE_BARS")

    return visible, latest_close


@dataclass(frozen=True)
class SessionVolumeProfile:
    instrument_id: str
    latest_bar_close: datetime
    bucket_width: Decimal
    buckets: tuple[tuple[int, Decimal], ...]
    point_of_control: int | None
    value_area: tuple[int, int] | None


def session_volume_profile(
    bars: tuple[MarketBar, ...],
    *,
    session_open: datetime,
    session_close: datetime,
    as_of: datetime,
    interval: timedelta,
    max_staleness: timedelta,
    bucket_width: Decimal,
    value_area_fraction: Decimal = Decimal("0.70"),
) -> SessionVolumeProfile:
    """Assign each bar's volume to the bucket containing its typical price.

    Bucket i covers [i * width, (i + 1) * width). The point of control is
    the highest-volume bucket, with ties going to the lower index. Expand
    the value area from that bucket toward the larger adjacent occupied
    bucket until the target is met, also breaking ties to the lower index.
    The returned inclusive bounds can span empty buckets. OHLCV does not
    reveal trade-level volume at price, order flow, or market depth.
    """
    if not bucket_width.is_finite() or bucket_width <= 0:
        raise ValueError("VOLUME_PROFILE_BUCKET_WIDTH_INVALID")
    if not value_area_fraction.is_finite() or not 0 < value_area_fraction <= 1:
        raise ValueError("VOLUME_PROFILE_VALUE_AREA_INVALID")

    visible, latest_close = _completed_session_bars(
        bars, session_open=session_open, session_close=session_close, as_of=as_of,
        interval=interval, max_staleness=max_staleness,
    )
    volumes: dict[int, Decimal] = {}
    width = Fraction(bucket_width)
    with localcontext(Context(prec=34)):
        for bar in visible:
            if bar.volume:
                typical = (Fraction(bar.high) + Fraction(bar.low) + Fraction(bar.close)) / 3
                index = typical // width
                volumes[index] = volumes.get(index, Decimal(0)) + bar.volume
        buckets = tuple(sorted(volumes.items()))
        poc, area = _profile_value_area(buckets, value_area_fraction)
    return SessionVolumeProfile(
        visible[0].instrument_id, latest_close, bucket_width, buckets, poc, area,
    )


def _profile_value_area(
    buckets: tuple[tuple[int, Decimal], ...],
    fraction: Decimal,
) -> tuple[int | None, tuple[int, int] | None]:
    if not buckets:
        return None, None
    peak = max(range(len(buckets)), key=lambda position: buckets[position][1])
    target = sum((volume for _, volume in buckets), Decimal(0)) * fraction
    left = right = peak
    contained = buckets[peak][1]
    while contained < target and (left > 0 or right + 1 < len(buckets)):
        if left > 0 and (right + 1 == len(buckets) or buckets[left - 1][1] >= buckets[right + 1][1]):
            left -= 1
            contained += buckets[left][1]
        else:
            right += 1
            contained += buckets[right][1]
    return buckets[peak][0], (buckets[left][0], buckets[right][0])
