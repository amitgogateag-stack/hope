from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, localcontext
from zoneinfo import ZoneInfo

import pytest

from hope.application.market_data.session_vwap import session_volume_profile, session_vwap
from hope.domain.market_data.models import MarketBar


MINUTE = timedelta(minutes=1)
START = datetime(2026, 11, 2, 9, 30, tzinfo=ZoneInfo("America/New_York"))
END = START + 3 * MINUTE


def bar(index, price="10", volume="1", instrument="TEST", delay=MINUTE):
    opened = START.astimezone(UTC) + index * MINUTE
    return MarketBar(
        instrument_id=instrument,
        event_time=opened,
        available_time=opened + delay,
        ingestion_time=opened + delay,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=volume,
    )


def calculate(bars, **overrides):
    options = dict(session_open=START, session_close=END, as_of=START + 2 * MINUTE,
                   interval=MINUTE, max_staleness=MINUTE)
    return session_vwap(bars, **(options | overrides))


def test_weighted_estimate_ignores_outside_and_incomplete_bars_and_sorts():
    result = calculate((bar(2, "999", delay=timedelta(0)), bar(1, "14", "3"),
                        bar(-1, "999"), bar(0), bar(3, "999")))
    assert result.estimated_vwap == Decimal("13")
    assert result.volume == Decimal("4")
    assert result.bar_count == 2
    assert result.latest_bar_close == datetime(2026, 11, 2, 14, 32, tzinfo=UTC)


def test_precision_is_independent_of_caller_decimal_context():
    sample = (bar(0, "10"), bar(1, "11", "2"))
    expected = calculate(sample)
    with localcontext(prec=4, rounding=ROUND_DOWN):
        assert calculate(sample) == expected
    assert expected.estimated_vwap == Decimal("10.66666666666666666666666666666667")


def test_zero_volume_has_no_estimate():
    assert calculate((bar(0, volume="0"), bar(1, volume="0"))).estimated_vwap is None


@pytest.mark.parametrize("bars", [
    (bar(1),),
    (bar(0), bar(0), bar(1)),
    (bar(0), bar(1, delay=2 * MINUTE)),
    (bar(0), bar(1).model_copy(update={"effective_time": END})),
    (bar(0), bar(1).model_copy(update={"event_time": START + timedelta(seconds=30)})),
])
def test_bad_grid_and_unavailable_data_fail_closed(bars):
    with pytest.raises(ValueError, match="VWAP_INCOMPLETE_OR_INVALID_BAR_GRID"):
        calculate(bars)


def test_mixed_instruments_fail_closed():
    with pytest.raises(ValueError, match="VWAP_REQUIRES_ONE_INSTRUMENT"):
        calculate((bar(0), bar(1, instrument="OTHER")))


def test_stale_session_and_no_completed_bar_fail_closed():
    with pytest.raises(ValueError, match="VWAP_STALE_BARS"):
        calculate((bar(0), bar(1), bar(2)), as_of=END + 2 * MINUTE)
    with pytest.raises(ValueError, match="VWAP_NO_COMPLETED_BARS"):
        calculate((bar(0),), as_of=START + timedelta(seconds=59))


def profile(bars, **overrides):
    options = dict(session_open=START, session_close=END, as_of=END,
                   interval=MINUTE, max_staleness=MINUTE, bucket_width=Decimal("2"))
    return session_volume_profile(bars, **(options | overrides))


def test_profile_uses_exact_boundaries_and_breaks_adjacent_ties_lower():
    result = profile((bar(2, "14", "2"), bar(0, "10", "2"), bar(1, "12", "4")))
    assert result.buckets == ((5, Decimal(2)), (6, Decimal(4)), (7, Decimal(2)))
    assert result.point_of_control == 6
    assert result.value_area == (5, 6)


def test_profile_breaks_point_of_control_ties_lower_across_sparse_buckets():
    result = profile((bar(0, "10", "3"), bar(1, "12", "0"), bar(2, "24", "3")))
    assert result.point_of_control == 5
    assert result.value_area == (5, 12)


def test_profile_zero_volume_has_no_point_or_value_area():
    result = profile(tuple(bar(i, volume="0") for i in range(3)))
    assert (result.buckets, result.point_of_control, result.value_area) == ((), None, None)


@pytest.mark.parametrize("overrides, reason", [
    ({"bucket_width": Decimal("0")}, "BUCKET_WIDTH"),
    ({"bucket_width": Decimal("NaN")}, "BUCKET_WIDTH"),
    ({"value_area_fraction": Decimal("1.1")}, "VALUE_AREA"),
])
def test_profile_rejects_invalid_policy(overrides, reason):
    with pytest.raises(ValueError, match=f"VOLUME_PROFILE_{reason}_INVALID"):
        profile((bar(0), bar(1), bar(2)), **overrides)


def test_profile_fails_closed_for_a_late_session_bar():
    with pytest.raises(ValueError, match="VWAP_INCOMPLETE_OR_INVALID_BAR_GRID"):
        profile((bar(0), bar(1), bar(2, delay=2 * MINUTE)))
