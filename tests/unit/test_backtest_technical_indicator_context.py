from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from hope.application.backtests.engine import DeterministicBacktest
from hope.application.backtests.technical_indicator_context import (
    build_pit_technical_indicator_context,
)
from hope.application.market_data.technical_indicators import TechnicalIndicatorConfig
from hope.domain.execution.models import OrderSide
from hope.domain.execution.simulator import CostModel
from hope.domain.market_data.context import build_pit_market_context
from hope.domain.market_data.models import MarketBar
from hope.domain.risk.models import RiskAssessment, RiskDecision
from hope.domain.signal.models import Signal, SignalType

INDIA = "11111111-1111-1111-1111-111111111111"
USA = "22222222-2222-2222-2222-222222222222"
START = datetime(2026, 1, 5, tzinfo=UTC)
CONFIG = TechnicalIndicatorConfig(
    rsi_period=2,
    ema_period=2,
    macd_fast_period=2,
    macd_slow_period=3,
    macd_signal_period=2,
    atr_period=2,
    momentum_period=2,
)


def bar(instrument_id: str, day: int, close_text: str) -> MarketBar:
    close = Decimal(close_text)
    observed = START + timedelta(days=day)
    return MarketBar(
        instrument_id=instrument_id,
        event_time=observed,
        available_time=observed,
        ingestion_time=observed,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=Decimal(1000),
    )


def paired_bars() -> tuple[MarketBar, ...]:
    return tuple(
        bar(instrument_id, day, close)
        for day, close in enumerate(("100", "101", "103", "104"))
        for instrument_id in (INDIA, USA)
    )


def test_context_uses_equal_semantics_and_stable_instrument_order():
    market = build_pit_market_context(paired_bars(), START + timedelta(days=2))
    features = build_pit_technical_indicator_context(market, config=CONFIG)

    assert tuple(item.instrument_id for item in features.snapshots) == (INDIA, USA)
    india = features.for_instrument(INDIA)
    usa = features.for_instrument(USA)
    assert india is not None and usa is not None
    assert india.input_count == usa.input_count == 3
    assert india.momentum_return == usa.momentum_return == Decimal("0.03")
    assert india.rsi == usa.rsi == Decimal(100)
    assert len(features.inputs_sha256) == 64


def test_unavailable_bar_cannot_enter_feature_digest_or_values():
    source = list(paired_bars())
    delayed = source[-2].model_copy(
        update={
            "available_time": START + timedelta(days=10),
            "ingestion_time": START + timedelta(days=10),
        }
    )
    source[-2] = delayed
    before = build_pit_technical_indicator_context(
        build_pit_market_context(source, START + timedelta(days=3)), config=CONFIG
    )
    after = build_pit_technical_indicator_context(
        build_pit_market_context(source, START + timedelta(days=10)), config=CONFIG
    )

    before_india = before.for_instrument(INDIA)
    after_india = after.for_instrument(INDIA)
    assert before_india is not None and after_india is not None
    assert before_india.input_count == 3
    assert after_india.input_count == 4
    assert before.inputs_sha256 != after.inputs_sha256


def test_synthetic_india_and_usa_features_drive_existing_backtest_evidence_path():
    def strategy(context):
        features = build_pit_technical_indicator_context(context, config=CONFIG)
        signals = []
        for snapshot in features.snapshots:
            if snapshot.input_count != 3 or snapshot.momentum_return is None:
                continue
            signals.append(
                Signal(
                    signal_id=uuid5(
                        NAMESPACE_URL,
                        f"hope:synthetic-indicator:{snapshot.instrument_id}:"
                        f"{snapshot.inputs_sha256}",
                    ),
                    instrument_id=UUID(snapshot.instrument_id),
                    strategy_version="synthetic-indicator-test-v1",
                    decision_time=context.as_of,
                    signal_type=SignalType.ENTRY,
                    conviction=Decimal("0.5"),
                    inputs_hash=snapshot.inputs_sha256,
                )
            )
        return tuple(signals)

    def risk(signal: Signal) -> RiskAssessment:
        return RiskAssessment(
            signal_id=signal.signal_id,
            decision=RiskDecision.APPROVE,
            reason_code="SYNTHETIC_TEST_APPROVED",
            approved_quantity=Decimal(1),
        )

    result = DeterministicBacktest(
        Decimal(10000),
        CostModel(
            version="synthetic-cost-v1",
            commission_rate=Decimal("0.001"),
            slippage_bps=Decimal(5),
        ),
    ).run(
        paired_bars(),
        strategy,
        risk,
        OrderSide.BUY,
        expected_instrument_ids=(INDIA, USA),
        expected_interval=timedelta(days=1),
    )

    assert len(result.decisions) == 2
    assert len(result.events) == 2
    assert {decision.signal.instrument_id for decision in result.decisions} == {
        UUID(INDIA),
        UUID(USA),
    }
    assert all(
        decision.signal.inputs_hash
        == build_pit_technical_indicator_context(
            build_pit_market_context(paired_bars(), decision.decision_time),
            config=CONFIG,
        )
        .for_instrument(str(decision.signal.instrument_id))
        .inputs_sha256
        for decision in result.decisions
    )
    assert result.final_state.positions[UUID(INDIA)].quantity == 1
    assert result.final_state.positions[UUID(USA)].quantity == 1
    assert result.metrics.final_equity < result.metrics.initial_equity
