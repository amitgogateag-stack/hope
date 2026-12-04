"""Exercise regime classification through a sealed synthetic PostgreSQL dataset."""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from hope.api.dashboard_regimes import synthetic_regime_projection, verified_synthetic_regimes
from hope.application.experiments.evaluation_protocol import REQUIRED_EVALUATION_STAGES, ResearchEvaluationPlanDefinition
from hope.application.experiments.market_regime import RegimeConfig
from hope.application.experiments.regime_portfolio import PortfolioResearchScope, observe_regime_portfolio
from hope.application.experiments.strategy_family_evaluation import StrategyFamilyEvaluationBindingError
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.domain.market_data.models import MarketBar
from hope.domain.execution.models import OrderSide
from hope.domain.execution.simulator import Fill
from hope.domain.portfolio.ledger import PortfolioLedger
from hope.domain.strategy_family import ResearchMarket
from hope.infrastructure.certified_regime import RegimeResearchScope, bind_certified_regime_evaluation, classify_certified_regime
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.postgres.migrations import apply_migrations
from hope.infrastructure.repositories.market_bars import SqlAlchemyMarketBarSink
from hope.infrastructure.repositories.market_contexts import PITMarketContextRepository
from hope.infrastructure.repositories.market_data_finalizer import SqlAlchemyMarketDataVersionFinalizer
from hope.infrastructure.repositories.market_data_manifest import SqlAlchemyMarketDataCoverageManifestRepository

D = Decimal
CONFIG = RegimeConfig(2, 5, 2, 3600, D(".025"), D(".65"), D(".12"), D(".035"),
                      D(".3"), D(".5"), D("1.5"))


@pytest.mark.integration
@pytest.mark.parametrize(("market", "exchange", "close_hour", "prices", "expected"), [
    (ResearchMarket.INDIA, "NSE", 10, [100, 103, 106, 109, 112, 115, 118], "BULL_TREND"),
    (ResearchMarket.USA, "NASDAQ", 21, [118, 115, 112, 109, 106, 103, 100], "BEAR_TREND"),
])
def test_regime_reads_completed_sealed_daily_bars(postgres_engine, market, exchange, close_hour, prices, expected):
    with postgres_engine.begin() as connection:
        apply_migrations(connection, Path(__file__).parents[2] / "migrations")

    with postgres_engine.connect() as connection:
        transaction = connection.begin()
        try:
            universe, universe_version, dataset, dataset_version = (uuid4() for _ in range(4))
            instrument_ids = {symbol: uuid4() for symbol in ("INDEX", "A", "B")}
            source = f"SYNTHETIC_REGIME_{market.value}"
            test_begin = datetime(2026, 11, 24, close_hour, tzinfo=UTC)
            day = timedelta(days=1)
            closes = tuple(test_begin + index * day for index in (0, 1, 2, 3, 6, 7, 8))
            publication_delay = timedelta(minutes=5)
            connection.execute(text("INSERT INTO instruments(instrument_id, canonical_symbol, exchange, status) "
                                    "VALUES (:id, :symbol, :exchange, 'ACTIVE')"), [
                {"id": item, "symbol": f"REGIME-{item}", "exchange": exchange}
                for item in instrument_ids.values()
            ])
            connection.execute(text("INSERT INTO universes(universe_id, name) VALUES (:id, :name)"),
                               {"id": universe, "name": f"regime-{universe}"})
            connection.execute(text("INSERT INTO universe_versions "
                                    "(universe_version_id, universe_id, version, pit_certified, declared_member_count) "
                                    "VALUES (:id, :universe, 'v1', TRUE, 3)"),
                               {"id": universe_version, "universe": universe})
            connection.execute(text("INSERT INTO universe_members(universe_version_id, instrument_id) "
                                    "VALUES (:version, :id)"),
                               [{"version": universe_version, "id": item} for item in instrument_ids.values()])
            connection.execute(text("INSERT INTO datasets(dataset_id, name, source, pit_certified) "
                                    "VALUES (:id, :name, :source, TRUE)"),
                               {"id": dataset, "name": f"regime-{dataset}", "source": source})
            connection.execute(text("INSERT INTO dataset_versions "
                                    "(dataset_version_id, dataset_id, version, vintage_label, immutable) "
                                    "VALUES (:version, :id, 'v1', 'staging', FALSE)"),
                               {"id": dataset, "version": dataset_version})
            requests = tuple(MarketDataRequest(
                source=source, source_symbols=tuple(sorted(instrument_ids)), start=end,
                end=end + day, interval=day,
            ) for end in closes)
            identities = {(source, symbol): item for symbol, item in instrument_ids.items()}
            SqlAlchemyMarketDataCoverageManifestRepository(connection).declare(
                dataset_version, universe_version, requests, identity_map=identities,
            )
            bars = tuple(
                MarketBar(instrument_id=str(item), event_time=end, available_time=end + publication_delay,
                          ingestion_time=end + publication_delay, open=price, high=price,
                          low=price, close=price, volume=1000)
                for end, price in zip(closes, prices, strict=True)
                for item in instrument_ids.values()
            )
            SqlAlchemyMarketBarSink(connection).append(dataset_version, bars)
            SqlAlchemyMarketDataVersionFinalizer(connection).finalize(
                dataset_version, requests, identity_map=identities,
            )
            scope = RegimeResearchScope(
                market, dataset_version, universe_version, instrument_ids["INDEX"],
                MarketSessionCalendar(tuple((end - timedelta(hours=5), end) for end in closes)),
                closes[0] - day, CONFIG,
            )

            def classify(clock, scoped=scope):
                return classify_certified_regime(connection, scope=scoped,
                                                expected_scope_sha256=scoped.digest, as_of=clock)

            connection.execute(text("SET LOCAL transaction_read_only = on"))
            decision = classify(closes[-1] + publication_delay)
            assert decision.label == expected
            assert decision.input_sha256 is not None
            protocol = {stage: {"synthetic": True} for stage in REQUIRED_EVALUATION_STAGES}
            protocol["regime_analysis"] = {"classifier_config_sha256": CONFIG.digest}
            plan = ResearchEvaluationPlanDefinition(variant_experiment_id="synthetic-trend", protocol=protocol)

            def bind(clock):
                return bind_certified_regime_evaluation(
                    connection, scope=scope, expected_scope_sha256=scope.digest, as_of=clock,
                    family="TIME_SERIES_TREND", evaluation_plan=plan,
                )

            admission = bind(closes[-1] + publication_delay)
            assert admission.canonical_evaluation.family_binding.market is market
            assert admission.regime_input_sha256 == decision.input_sha256
            with pytest.raises(StrategyFamilyEvaluationBindingError, match="REGIME_UNKNOWN"):
                bind(closes[-1])
            before_publication = classify(closes[-1])
            assert before_publication.reason == "INCOMPLETE_PANEL_COVERAGE"
            assert before_publication.disposition == "NO_TRADE"
            other_market = ResearchMarket.USA if market is ResearchMarket.INDIA else ResearchMarket.INDIA
            assert classify(closes[-1] + publication_delay, replace(scope, market=other_market)).reason == (
                "INSTRUMENT_MARKET_MISMATCH"
            )
            ledger = PortfolioLedger(D(1000))
            for symbol, side, quantity in (("A", OrderSide.BUY, 2), ("B", OrderSide.SELL, 1)):
                ledger.apply_fill(Fill(uuid4(), uuid4(), uuid4(), instrument_ids[symbol], side,
                                       D(quantity), D(prices[0]), D(1), D(0), "synthetic-regime-portfolio"))
            marks = PITMarketContextRepository(connection).get(
                dataset_version, as_of=decision.as_of, universe_version_id=universe_version,
                instrument_ids=(instrument_ids["A"], instrument_ids["B"]),
            )
            portfolio_scope = PortfolioResearchScope(
                market, ((instrument_ids["A"], "TECHNOLOGY"), (instrument_ids["B"], "FINANCIALS")),
                600, D(".1"), CONFIG.digest,
            )
            portfolio = observe_regime_portfolio(
                ledger, marks, decision, scope=portfolio_scope, expected_scope_sha256=portfolio_scope.digest,
                peak_equity=D(1000),
            )
            assert portfolio.net_exposure == prices[-1]
            assert portfolio.valuation.total_pnl == prices[-1] - prices[0] - 2
            projection = verified_synthetic_regimes(
                synthetic_regime_projection((before_publication, decision), portfolios=(portfolio,)),
                generated=decision.as_of, observed_at=decision.as_of,
            )
            assert projection["markets"][market.value]["portfolio_at_decision"]["regime_input_sha256"] == decision.input_sha256
            output = os.getenv("HOPE_SYNTHETIC_REGIME_RECEIPT_DIR")
            if output is not None:
                path = Path(output) / f"SYNTHETIC_REGIME_{market.value}.json"
                version = int(connection.exec_driver_sql("SHOW server_version_num").scalar_one())
                receipt = {
                    "schema": "hope.synthetic-regime-receipt.v1", "market": market.value,
                    "source_commit": os.environ["HOPE_SOURCE_COMMIT"],
                    "tested_commit": os.environ["HOPE_TESTED_COMMIT"],
                    "postgres_major": version // 10000,
                    "generated_at": decision.as_of.isoformat(), "projection": projection,
                }
                path.write_text(json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n",
                                encoding="utf-8", newline="\n")
        finally:
            transaction.rollback()
