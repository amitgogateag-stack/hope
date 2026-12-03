from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from hope.application.market_data.technical_indicators import (
    TechnicalIndicatorConfig,
    calculate_technical_indicators,
)
from hope.domain.market_data.models import MarketBar

START = datetime(2026, 1, 2, tzinfo=UTC)
CONFIG = TechnicalIndicatorConfig(
    rsi_period=2,
    ema_period=3,
    macd_fast_period=2,
    macd_slow_period=3,
    macd_signal_period=2,
    atr_period=2,
    momentum_period=2,
)


def bars(
    closes: tuple[str, ...],
    *,
    instrument_id: str,
) -> tuple[MarketBar, ...]:
    result = []
    for index, close_text in enumerate(closes):
        close = Decimal(close_text)
        event_time = START + timedelta(days=index)
        result.append(
            MarketBar(
                instrument_id=instrument_id,
                event_time=event_time,
                available_time=event_time + timedelta(hours=1),
                ingestion_time=event_time + timedelta(hours=2),
                open=close,
                high=close + 1,
                low=max(close - 1, Decimal("0.01")),
                close=close,
                volume=Decimal(1000),
            )
        )
    return tuple(result)


@pytest.mark.parametrize("market", ["INDIA", "USA"])
def test_same_synthetic_path_has_equal_indicator_semantics_for_both_markets(market):
    timeline = calculate_technical_indicators(
        bars(("10", "11", "12", "13", "14"), instrument_id=f"{market}-SYNTHETIC"),
        config=CONFIG,
    )

    assert timeline[0].ema is None and timeline[1].ema is None
    assert timeline[2].ema == Decimal(11)
    assert timeline[3].ema == Decimal(12)
    assert timeline[2].rsi == Decimal(100)
    assert timeline[1].atr == Decimal(2)
    assert timeline[2].momentum_return == Decimal("0.2")
    assert timeline[2].macd == Decimal("0.5")
    assert timeline[3].macd_signal == Decimal("0.5")
    assert timeline[3].macd_histogram == Decimal(0)
    assert all(snapshot.instrument_id == f"{market}-SYNTHETIC" for snapshot in timeline)


def test_prefix_results_do_not_change_when_future_bars_are_appended():
    source = bars(("10", "11", "9", "12", "8"), instrument_id="PIT-SYNTHETIC")
    prefix = calculate_technical_indicators(source[:4], config=CONFIG)
    complete = calculate_technical_indicators(source, config=CONFIG)

    assert complete[:4] == prefix
    assert complete[3].input_count == 4
    assert complete[3].inputs_sha256 != complete[4].inputs_sha256


def test_digest_binds_config_and_exact_ohlcv_prefix():
    source = bars(("10", "11", "9"), instrument_id="DIGEST-SYNTHETIC")
    baseline = calculate_technical_indicators(source, config=CONFIG)[-1]
    changed_bar = source[-1].model_copy(update={"volume": Decimal(1001)})
    changed_data = calculate_technical_indicators(
        (*source[:-1], changed_bar), config=CONFIG
    )[-1]
    changed_config = calculate_technical_indicators(
        source,
        config=TechnicalIndicatorConfig(
            rsi_period=2,
            ema_period=4,
            macd_fast_period=2,
            macd_slow_period=3,
            macd_signal_period=2,
            atr_period=2,
            momentum_period=2,
        ),
    )[-1]

    assert baseline.inputs_sha256 != changed_data.inputs_sha256
    assert baseline.inputs_sha256 != changed_config.inputs_sha256


def test_rsi_flat_and_falling_paths_are_explicit():
    flat = calculate_technical_indicators(
        bars(("10", "10", "10"), instrument_id="FLAT"), config=CONFIG
    )
    falling = calculate_technical_indicators(
        bars(("10", "9", "8"), instrument_id="FALLING"), config=CONFIG
    )
    assert flat[-1].rsi == Decimal(50)
    assert falling[-1].rsi == Decimal(0)


def test_atr_accounts_for_gap_from_previous_close():
    source = list(bars(("10", "15"), instrument_id="GAP"))
    source[1] = source[1].model_copy(
        update={"open": Decimal(15), "high": Decimal(16), "low": Decimal(15)}
    )
    result = calculate_technical_indicators(tuple(source), config=CONFIG)
    assert result[-1].atr == Decimal(4)  # mean of first TR=2 and gap TR=6


def test_mixed_instruments_and_temporal_regressions_fail_closed():
    source = bars(("10", "11"), instrument_id="ONE")
    with pytest.raises(ValueError, match="SINGLE_INSTRUMENT_REQUIRED"):
        calculate_technical_indicators(
            (source[0], source[1].model_copy(update={"instrument_id": "TWO"})),
            config=CONFIG,
        )
    with pytest.raises(ValueError, match="EVENT_TIME_NOT_STRICT"):
        calculate_technical_indicators((source[1], source[0]), config=CONFIG)
    with pytest.raises(ValueError, match="AVAILABILITY_REGRESSION"):
        calculate_technical_indicators(
            (
                source[0],
                source[1].model_copy(
                    update={
                        "available_time": source[0].available_time
                        - timedelta(seconds=1)
                    }
                ),
            ),
            config=CONFIG,
        )
    with pytest.raises(ValueError, match="INGESTION_REGRESSION"):
        calculate_technical_indicators(
            (
                source[0],
                source[1].model_copy(
                    update={
                        "ingestion_time": source[0].ingestion_time
                        - timedelta(seconds=1)
                    }
                ),
            ),
            config=CONFIG,
        )


def test_config_and_input_contracts_are_strict():
    with pytest.raises(ValueError, match="PERIOD_INVALID"):
        TechnicalIndicatorConfig(rsi_period=0)
    with pytest.raises(ValueError, match="FAST_PERIOD_MUST_BE_SHORTER"):
        TechnicalIndicatorConfig(macd_fast_period=26, macd_slow_period=12)
    with pytest.raises(ValueError, match="BARS_REQUIRED"):
        calculate_technical_indicators((), config=CONFIG)
