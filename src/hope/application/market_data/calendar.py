from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class MarketSessionCalendar:
    """Explicit UTC trading sessions used to distinguish expected session gaps.

    Sessions are half-open intervals ``[open, close)`` and must be supplied in
    chronological order. The calendar is intentionally data-driven so exchange-
    specific holidays and session hours can be supplied without embedding an
    exchange assumption in the quality engine.
    """

    sessions: tuple[tuple[datetime, datetime], ...]

    def __post_init__(self) -> None:
        previous_close: datetime | None = None
        normalized: list[tuple[datetime, datetime]] = []
        for session_open, session_close in self.sessions:
            start = _aware(session_open)
            end = _aware(session_close)
            if end <= start:
                raise ValueError("SESSION_CLOSE_MUST_FOLLOW_OPEN")
            if previous_close is not None and start < previous_close:
                raise ValueError("SESSIONS_MUST_BE_NON_DECREASING")
            normalized.append((start, end))
            previous_close = end
        object.__setattr__(self, "sessions", tuple(normalized))

    def contains(self, event_time: datetime) -> bool:
        value = _aware(event_time)
        return any(start <= value < end for start, end in self.sessions)

    def shares_session(self, first: datetime, second: datetime) -> bool:
        """Return whether both timestamps belong to the same declared session."""
        left = _aware(first)
        right = _aware(second)
        return any(
            start <= left < end and start <= right < end
            for start, end in self.sessions
        )

    def is_on_interval_grid(
        self,
        event_time: datetime,
        interval: timedelta,
    ) -> bool:
        """Return whether an in-session timestamp aligns to its session open."""
        value = _aware(event_time)
        if interval <= timedelta(0):
            raise ValueError("EXPECTED_INTERVAL_MUST_BE_POSITIVE")
        return any(
            start <= value < end and (value - start) % interval == timedelta(0)
            for start, end in self.sessions
        )

    def expected_times(
        self,
        start: datetime,
        end: datetime,
        interval: timedelta,
    ) -> tuple[datetime, ...]:
        """Return declared in-session grid timestamps in ``[start, end)``."""
        start = _aware(start)
        end = _aware(end)
        if interval <= timedelta(0):
            raise ValueError("EXPECTED_INTERVAL_MUST_BE_POSITIVE")
        if end <= start:
            return ()

        expected: list[datetime] = []
        for session_open, session_close in self.sessions:
            window_start = max(start, session_open)
            window_end = min(end, session_close)
            if window_end <= window_start:
                continue
            remainder = (window_start - session_open) % interval
            adjustment = interval - remainder if remainder else timedelta(0)
            # Check bounds before arithmetic: the next grid point may lie
            # outside both the query and datetime's representable range.
            if adjustment >= window_end - window_start:
                continue
            cursor = window_start + adjustment
            while cursor < window_end:
                expected.append(cursor)
                if window_end - cursor <= interval:
                    break
                cursor += interval
        return tuple(expected)

    def expected_intermediate_times(
        self,
        previous: datetime,
        current: datetime,
        interval: timedelta,
    ) -> tuple[datetime, ...]:
        """Return expected bar timestamps strictly between two observations."""
        previous = _aware(previous)
        current = _aware(current)
        if interval <= timedelta(0):
            raise ValueError("EXPECTED_INTERVAL_MUST_BE_POSITIVE")
        if current <= previous:
            return ()
        return self.expected_times(previous + timedelta.resolution, current, interval)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("HOPE timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)
