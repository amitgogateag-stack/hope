"""Synthetic LAB recipe only; never a registered operational strategy."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Connection

from hope.application.backtests.engine import BacktestResult, DeterministicBacktest
from hope.application.backtests.technical_indicator_context import (
    build_pit_technical_indicator_context,
)
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.application.market_data.technical_indicators import TechnicalIndicatorSnapshot
from hope.application.trading.risk import assess_portfolio_entry_signal
from hope.domain.execution import CostModel, OrderSide
from hope.domain.market_data.context import PITMarketContext
from hope.domain.market_data.models import MarketBar
from hope.domain.portfolio.ledger import PortfolioState
from hope.domain.risk.inputs import build_portfolio_entry_risk_inputs
from hope.domain.risk.models import RiskAssessment
from hope.domain.risk.portfolio import PortfolioRiskEngine, PortfolioRiskLimits
from hope.domain.signal.models import Signal, SignalType
from hope.infrastructure.market_data.ingestion import RawMarketBar
from hope.infrastructure.market_data.pipeline import ingest_market_data_window
from hope.infrastructure.market_data.provider import (
    MarketDataRequest,
    ProviderMarketDataBatch,
)
from hope.infrastructure.repositories.market_bars import SqlAlchemyMarketBarSink


SYNTHETIC_VOLUME_PARTICIPATION = Decimal("0.1")


def ready_features(context: PITMarketContext) -> TechnicalIndicatorSnapshot | None:
    features = build_pit_technical_indicator_context(context).snapshots
    assert len(features) == 1
    feature = features[0]
    ready = all(
        value is not None
        for value in (
            feature.ema,
            feature.rsi,
            feature.macd,
            feature.macd_signal,
            feature.macd_histogram,
            feature.atr,
            feature.momentum_return,
        )
    )
    return feature if ready else None


def run_costed_research(
    bars: tuple[MarketBar, ...],
    *,
    minimum_decision_time: datetime | None = None,
    risk_limits: PortfolioRiskLimits | None = None,
    emit: bool = True,
) -> BacktestResult:
    """One fixed neutral-market hypothesis, with actual existing risk checks.

    Commission 0.1% and slippage 2bps are explicit synthetic assumptions,
    not a claim that all Indian/US exchange or statutory charges are covered.
    The constant-price experiment deliberately loses its transaction costs.
    """
    emitted = False
    latest: TechnicalIndicatorSnapshot | None = None

    def strategy(context: PITMarketContext) -> Signal | None:
        nonlocal emitted, latest
        latest = ready_features(context)
        if not emit or emitted or latest is None:
            return None
        if minimum_decision_time is not None and context.as_of < minimum_decision_time:
            return None
        emitted = True
        return Signal(
            signal_id=uuid5(
                NAMESPACE_URL,
                "SYNTHETIC_LAB:" + latest.instrument_id + context.as_of.isoformat(),
            ),
            instrument_id=UUID(latest.instrument_id),
            strategy_version="v1",
            decision_time=context.as_of,
            signal_type=SignalType.ENTRY,
            conviction=Decimal("0.5"),
            inputs_hash=latest.inputs_sha256,
        )

    def risk(signal: Signal) -> RiskAssessment:
        assert latest is not None
        inputs = build_portfolio_entry_risk_inputs(
            signal_id=signal.signal_id,
            instrument_id=signal.instrument_id,
            strategy_version=signal.strategy_version,
            proposed_quantity=Decimal(2),
            reference_price=latest.close,
            portfolio_state=PortfolioState(Decimal(1000), {}),
            marks={signal.instrument_id: latest.close},
            current_strategy_exposure=Decimal(0),
            session_start_equity=Decimal(1000),
            peak_equity=Decimal(1000),
        )
        assessment = assess_portfolio_entry_signal(
            signal,
            inputs,
            PortfolioRiskEngine(
                risk_limits
                if risk_limits is not None
                else PortfolioRiskLimits(
                    max_position_notional=Decimal(500),
                    max_gross_exposure=Decimal(1000),
                    max_open_positions=5,
                )
            ),
        )
        return assessment

    return DeterministicBacktest(
        Decimal(1000),
        CostModel("m2-cost-v1", Decimal("0.001"), Decimal(2)),
        max_volume_participation=SYNTHETIC_VOLUME_PARTICIPATION,
    ).run(
        bars,
        strategy,
        risk,
        OrderSide.BUY,
        expected_instrument_ids=(bars[0].instrument_id,),
        expected_interval=timedelta(minutes=1),
        session_calendar=MarketSessionCalendar(
            ((bars[0].event_time, bars[-1].event_time + timedelta(minutes=1)),)
        ),
    )


def ingest_synthetic(
    connection: Connection,
    dataset: UUID,
    request: MarketDataRequest,
    identities: Mapping[tuple[str, str], UUID],
    bars: tuple[MarketBar, ...],
) -> None:
    class SyntheticProvider:
        source = request.source

        def fetch_bars(
            self, observed_request: MarketDataRequest
        ) -> ProviderMarketDataBatch:
            assert observed_request == request
            raw = tuple(
                RawMarketBar(
                    source=request.source,
                    source_symbol="ABC",
                    event_time=b.event_time,
                    available_time=b.available_time,
                    ingestion_time=b.ingestion_time,
                    open=b.open,
                    high=b.high,
                    low=b.low,
                    close=b.close,
                    volume=b.volume,
                )
                for b in bars
            )
            return ProviderMarketDataBatch(
                request.source, observed_request, raw, request.end
            )

    batch = ingest_market_data_window(
        SyntheticProvider(),
        SqlAlchemyMarketBarSink(connection),
        dataset,
        request,
        identity_map=identities,
    )
    assert not batch.rejections and len(batch.bars) == len(bars)
