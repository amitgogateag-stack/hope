from datetime import datetime, timedelta, timezone

import pytest

from hope.application.market_data.calendar import MarketSessionCalendar


def dt(hour: int, minute: int = 0, day: int = 28) -> datetime:
    return datetime(2026, 8, day, hour, minute, tzinfo=timezone.utc)


def test_calendar_allows_overnight_gap_between_sessions():
    calendar = MarketSessionCalendar(
        sessions=(
            (dt(10), dt(16)),
            (dt(10, day=29), dt(16, day=29)),
        )
    )
    assert calendar.expected_intermediate_times(dt(15, 59), dt(10, day=29), timedelta(minutes=1)) == ()


def test_calendar_detects_missing_intraday_timestamp():
    calendar = MarketSessionCalendar(sessions=((dt(10), dt(16)),))
    assert calendar.expected_intermediate_times(dt(10), dt(10, 2), timedelta(minutes=1)) == (dt(10, 1),)


def test_calendar_rejects_overlapping_sessions():
    with pytest.raises(ValueError, match="SESSIONS_MUST_BE_NON_DECREASING"):
        MarketSessionCalendar(sessions=((dt(10), dt(12)), (dt(11), dt(13))))


def test_calendar_rejects_naive_session_timestamp():
    with pytest.raises(ValueError, match="timezone-aware"):
        MarketSessionCalendar(sessions=((datetime(2026, 8, 28, 10), dt(12)),))


def test_calendar_rejects_non_positive_interval():
    calendar = MarketSessionCalendar(sessions=((dt(10), dt(16)),))
    with pytest.raises(ValueError, match="EXPECTED_INTERVAL_MUST_BE_POSITIVE"):
        calendar.expected_intermediate_times(dt(10), dt(11), timedelta(0))


def test_calendar_identifies_timestamps_in_the_same_session():
    calendar = MarketSessionCalendar(
        sessions=((dt(10), dt(16)), (dt(10, day=29), dt(16, day=29)))
    )

    assert calendar.shares_session(dt(10), dt(15, 59))
    assert not calendar.shares_session(dt(15, 59), dt(10, day=29))


def test_calendar_anchors_interval_grid_to_session_open():
    calendar = MarketSessionCalendar(sessions=((dt(10), dt(16)),))

    assert calendar.is_on_interval_grid(dt(10, 1), timedelta(minutes=1))
    assert not calendar.is_on_interval_grid(
        dt(10).replace(second=30),
        timedelta(minutes=1),
    )


def test_calendar_expected_times_excludes_closed_market_gap():
    calendar = MarketSessionCalendar(
        sessions=(
            (dt(10), dt(16)),
            (dt(10, day=29), dt(16, day=29)),
        )
    )

    assert calendar.expected_times(
        dt(15, 59),
        dt(10, 2, day=29),
        timedelta(minutes=1),
    ) == (dt(15, 59), dt(10, day=29), dt(10, 1, day=29))


def test_off_grid_query_still_finds_declared_bar_times():
    calendar = MarketSessionCalendar(sessions=((dt(10), dt(11)),))
    assert calendar.expected_times(
        dt(10).replace(second=30), dt(10, 3), timedelta(minutes=1)
    ) == (dt(10, 1), dt(10, 2))


@pytest.mark.parametrize(
    "first_open,second_open,interval",
    [
        # Supplied fixtures, not independently qualified exchange schedules.
        ("2026-08-28T09:15:00+05:30", "2026-08-29T10:00:00+05:30", 30),
        ("2026-03-06T09:30:00-05:00", "2026-03-09T09:30:00-04:00", 45),
    ],
)
def test_each_supplied_india_usa_session_has_its_own_grid(
    first_open, second_open, interval
):
    first = datetime.fromisoformat(first_open)
    second = datetime.fromisoformat(second_open)
    step = timedelta(minutes=interval)
    calendar = MarketSessionCalendar(
        sessions=((first, first + step * 2), (second, second + step * 2))
    )
    assert calendar.expected_times(first, second + step * 2, step) == tuple(
        value.astimezone(timezone.utc)
        for value in (first, first + step, second, second + step)
    )


def test_short_session_gap_does_not_hide_next_opening():
    calendar = MarketSessionCalendar(
        sessions=((dt(10), dt(10, 5)), (dt(10, 10), dt(11)))
    )
    assert calendar.expected_intermediate_times(
        dt(10), dt(10, 40), timedelta(minutes=30)
    ) == (dt(10, 10),)


def test_intermediate_times_exclude_both_observations_on_microsecond_grid():
    start = dt(10)
    step = timedelta(microseconds=1)
    calendar = MarketSessionCalendar(sessions=((start, start + step * 4),))
    assert calendar.expected_intermediate_times(start, start + step * 3, step) == (
        start + step, start + step * 2
    )


def test_grid_iteration_does_not_overflow_past_exclusive_end():
    end = datetime.max.replace(tzinfo=timezone.utc)
    start = end - timedelta(seconds=1)
    calendar = MarketSessionCalendar(sessions=((start, end),))
    assert calendar.expected_times(start, end, timedelta(days=1)) == (start,)
    assert calendar.expected_times(
        start + timedelta(microseconds=1), end, timedelta(days=1)
    ) == ()
