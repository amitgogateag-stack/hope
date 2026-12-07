"""Synthetic LAB recipe only; never a registered operational strategy."""

import csv
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Connection, text

from hope.api.market_data_export_qualification import qualify_provider_export
from hope.application.backtests.engine import BacktestResult, DeterministicBacktest
from hope.application.backtests.technical_indicator_context import (
    build_pit_technical_indicator_context,
)
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.application.market_data.lab_import import (
    ingest_verified_export_to_lab,
    validate_lab_import_receipt,
)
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
from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.provider_rights import ProviderRightsReview
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
)
from hope.infrastructure.repositories.market_contexts import PITMarketContextRepository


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
    universe: UUID,
    request: MarketDataRequest,
    identities: Mapping[tuple[str, str], UUID],
    bars: tuple[MarketBar, ...],
    *,
    directory: Path,
    database: str,
) -> tuple[
    tuple[MarketBar, ...],
    dict[str, object],
    MarketDataStorageAuthorization,
    ProviderRightsReview,
]:
    source_symbol, = request.source_symbols
    fields = ("event_time", "available_time", "ingestion_time", "effective_time",
              "open", "high", "low", "close", "volume")
    export = directory / "synthetic.csv"
    with export.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("source", "source_symbol", *fields))
        for bar in bars:
            values = [getattr(bar, field) for field in fields]
            writer.writerow((request.source, source_symbol, *(
                value.isoformat() if isinstance(value, datetime) else value
                for value in values
            )))
    observed_at = datetime.now(UTC)
    evidence = MarketDataFileEvidence(
        source=request.source,
        payload_sha256=hashlib.sha256(export.read_bytes()).hexdigest(),
        provider_contract_sha256=hashlib.sha256(b"HOPE synthetic fixture contract").hexdigest(),
        observed_at=observed_at,
    )
    instrument = identities[request.source, source_symbol]
    exchange: str = connection.execute(
        text("SELECT exchange FROM instruments WHERE instrument_id=:instrument"),
        {"instrument": instrument},
    ).scalar_one()
    if exchange in {"NSE", "BSE"}:
        market = "INDIA"
    elif exchange in {"NYSE", "NASDAQ", "AMEX", "ARCA"}:
        market = "USA"
    else:
        raise ValueError("SYNTHETIC_PROVIDER_RIGHTS_MARKET_UNAVAILABLE")
    provider_rights_review = ProviderRightsReview(
        source=request.source,
        market=market,
        provider_account_sha256=hashlib.sha256(
            b"HOPE synthetic fixture account"
        ).hexdigest(),
        provider_contract_sha256=evidence.provider_contract_sha256,
        decision_receipt_sha256=hashlib.sha256(b"HOPE synthetic fixture grant").hexdigest(),
        rights=(
            ("MARKET_DATA_ACCESS", "GRANTED"),
            ("RESEARCH_STORAGE", "GRANTED"),
            ("PRIVATE_DASHBOARD_DISPLAY", "GRANTED"),
            ("DERIVED_ANALYTICS", "GRANTED"),
            ("BACKTESTING", "GRANTED"),
            ("PAPER_SIMULATION", "GRANTED"),
            ("BACKUP_RETENTION", "PENDING"),
            ("EXCHANGE_LICENSING", "GRANTED"),
        ),
        valid_from=observed_at,
        valid_until=observed_at + timedelta(hours=2),
        retain_until=observed_at + timedelta(hours=1),
    )
    authorization = provider_rights_review.storage_authorization()
    plan = {
        "schema": "hope.market-data-export-plan.v1",
        "universe_version_id": str(universe),
        "source": request.source,
        "window": {
            "start": request.start.isoformat(),
            "end": request.end.isoformat(),
            "interval_seconds": int(request.interval.total_seconds()),
        },
        "instruments": [{"source_symbol": source_symbol, "instrument_id": str(instrument)}],
    }
    plan_path = directory / "synthetic-plan.json"
    plan_bytes = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    plan_path.write_bytes(plan_bytes)
    qualified = qualify_provider_export(
        plan_path=plan_path,
        plan_sha256=hashlib.sha256(plan_bytes).hexdigest(),
        export_path=export,
        export_sha256=evidence.payload_sha256,
        provider_contract_sha256=evidence.provider_contract_sha256,
        observed_at=observed_at,
    )
    # The importer owns the transaction that opens the export and seals the data.
    connection.commit()
    receipt = ingest_verified_export_to_lab(
        connection,
        expected_database_name=database,
        dataset_version_id=dataset,
        universe_version_id=universe,
        requests=(request,),
        identity_map=identities,
        export_path=export,
        evidence=evidence,
        provider_rights_review=provider_rights_review,
        storage_authorization=authorization,
        qualification_receipt=qualified,
    )
    stored = PITMarketContextRepository(connection).get(
        dataset, as_of=bars[-1].event_time, universe_version_id=universe,
        instrument_ids=(instrument,),
        storage_authorization=authorization,
    )
    assert len(stored.bars) == len(bars) == receipt["bar_count"]
    return (
        stored.bars,
        validate_lab_import_receipt(receipt),
        authorization,
        provider_rights_review,
    )
