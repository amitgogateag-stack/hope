"""Connected SYNTHETIC LAB chain in a fresh disposable database per case.

The existing seed explicitly models reviewer classification for tests. This is
not an independent production attestor or evidence of a profitable strategy.
No database policy, trigger, signature or expiry assertion is disabled.
"""

import hashlib
import json
import os
import runpy
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from synthetic_research_recipe import (
    SYNTHETIC_VOLUME_PARTICIPATION,
    ingest_synthetic,
    ready_features,
    run_costed_research,
)
from test_certified_paper_bridge import configuration

from hope.api.dashboard_snapshot import build_dashboard_snapshot
from hope.api.dashboard_snapshot_refresh import refresh_once
from hope.application.jobs import create_scheduled_job_run
from hope.application.paper import PaperCycleOutcome
from hope.application.paper.context import PaperCycleContext
from hope.domain.portfolio.valuation import value_portfolio
from hope.domain.risk.portfolio import PortfolioRiskLimits
from hope.domain.signal.models import Signal, SignalType
from hope.domain.strategy.candidates import StrategyMarket
from hope.domain.strategy.models import ParameterSnapshot, Strategy
from hope.infrastructure.certified_paper import (
    CertifiedPaperDefinition,
    CertifiedResearchPaperWork,
)
from hope.infrastructure.paper_runtime import (
    PaperJobDefinition,
    PaperJobRegistry,
    run_paper_once,
)
from hope.infrastructure.postgres.migrations import apply_migrations
from hope.infrastructure.repositories.market_contexts import PITMarketContextRepository
from hope.infrastructure.repositories.paper_portfolio import (
    SqlAlchemyPaperPortfolioRepository,
)
from hope.infrastructure.scheduling.paper_reconciliation import (
    authenticate_successful_paper_run,
)

ROOT = Path(__file__).parents[2]
seed = runpy.run_path(str(Path(__file__).with_name("m2_research_fixture.py")))["seed"]


def _required_commit(name: str) -> str:
    value = os.getenv(name)
    if value is None or len(value) != 40:
        raise ValueError(f"{name}_REQUIRED")
    try:
        int(value, 16)
    except ValueError as error:
        raise ValueError(f"{name}_INVALID") from error
    return value.lower()


class SyntheticIndicatorStrategy(Strategy):
    name = "SYNTHETIC_LAB_INDICATOR_CHAIN"
    version = "v1"

    def __init__(self, run, emit):
        self.run, self.emit, self.calls, self.features = run, emit, [], []

    def generate_signals(
        self, market_context, universe, universe_members, parameters, inputs_hash
    ):
        self.calls.append(market_context)
        feature = ready_features(market_context)
        assert feature is not None
        assert feature.input_count >= 34
        assert feature.ema == Decimal(100) and feature.rsi == Decimal(50)
        assert feature.macd == feature.macd_signal == feature.macd_histogram == 0
        assert feature.atr == 2 and feature.momentum_return == 0
        self.features.append(feature)
        if not self.emit:
            return ()
        values = {
            "instrument_id": universe_members[0].instrument_id,
            "strategy_version": self.version,
            "decision_time": market_context.as_of,
            "signal_type": SignalType.ENTRY,
            "conviction": Decimal("0.5"),
            "inputs_hash": inputs_hash,
        }
        return (
            Signal(signal_id=PaperCycleContext(self.run).signal_id(**values), **values),
        )


@pytest.mark.integration
@pytest.mark.parametrize(
    "market,currency,hour",
    [(StrategyMarket.INDIA, "INR", 5), (StrategyMarket.USA, "USD", 15)],
)
@pytest.mark.parametrize("scenario", ["FILLED", "NO_TRADE", "RISK_BLOCKED"])
def test_connected_synthetic_research_chain(
    postgres_engine, tmp_path, market, currency, hour, scenario
):
    # Refuse a non-local database before even requesting disposable resources.
    assert postgres_engine.url.host in {None, "localhost", "127.0.0.1", "postgres"}
    if (
        os.getenv("CI") != "true"
        and os.getenv("HOPE_DISPOSABLE_POSTGRES_ACCEPTANCE") != "1"
    ):
        pytest.skip("explicit disposable PostgreSQL acceptance required")
    source_commit = _required_commit("HOPE_SOURCE_COMMIT")
    tested_commit = _required_commit("HOPE_TESTED_COMMIT")
    database = "hope_lab_chain_" + uuid4().hex
    reservation = os.getenv("HOPE_SYNTHETIC_DATABASE_RESERVATION")
    lifecycle = None
    admin = None
    engine = None
    if reservation:
        from database_lifecycle import DatabaseLifecycle

        lifecycle = DatabaseLifecycle(reservation, postgres_engine.url)
    else:
        admin = create_engine(postgres_engine.url, isolation_level="AUTOCOMMIT")
    created = False
    try:
        if lifecycle is not None:
            lifecycle.create(database)
        else:
            with admin.connect() as connection:
                connection.exec_driver_sql(f'CREATE DATABASE "{database}"')
            created = True
        engine = create_engine(
            postgres_engine.url.set(database=database),
            connect_args={
                "connect_timeout": 5,
                "options": "-c statement_timeout=15000 -c lock_timeout=10000",
            },
        )
        with engine.begin() as connection:
            apply_migrations(connection, ROOT / "migrations")
        refresh_output = tmp_path / "snapshot.json"
        refresh_status = tmp_path / "refresh-status.json"
        database_url = engine.url.render_as_string(hide_password=False)

        def publish_snapshot():
            assert refresh_once(
                refresh_output,
                refresh_status,
                database_url,
                expected_database=database,
                deployed_commit=source_commit,
            )
            raw = refresh_output.read_bytes()
            status = json.loads(refresh_status.read_bytes())
            snapshot = json.loads(raw)
            assert status["state"] == "CURRENT"
            assert status["snapshot_sha256"] == hashlib.sha256(raw).hexdigest()
            assert status["snapshot_generated_at"] == snapshot["generated_at"]
            return snapshot

        before_research = publish_snapshot()
        assert before_research["research"]["run_count"] == 0
        settings = configuration(blocked=scenario == "RISK_BLOCKED")
        settings["paper_execution"]["market"] = market.value
        settings["synthetic_lab"] = {"scenario": scenario, "currency": currency}
        limits = PortfolioRiskLimits(**settings["paper_execution"]["risk_limits"])
        research = []
        walk_forward = []

        def backtest(bars):
            result = run_costed_research(
                bars, risk_limits=limits, emit=scenario != "NO_TRADE"
            )
            research.append(result)
            return result

        def evaluation(stage, evidence, bars):
            evidence = {**evidence, "scope": "EXPLICIT_SYNTHETIC_TEST_REVIEW_MODEL"}
            if stage != "walk_forward":
                return evidence
            # Fixed settings; test windows do not overlap. Training prefixes are
            # used only for indicator warm-up, with no training-window orders.
            for training_count, end in ((34, 38), (38, 40)):
                cutoff = bars[training_count].event_time
                result = run_costed_research(
                    bars[:end],
                    minimum_decision_time=cutoff,
                    risk_limits=limits,
                    emit=scenario != "NO_TRADE",
                )
                assert all(d.decision_time >= cutoff for d in result.decisions)
                assert len(result.events) == int(scenario == "FILLED")
                walk_forward.append(
                    {
                        "train_end": bars[training_count - 1].event_time.isoformat(),
                        "test_start": cutoff.isoformat(),
                        "test_end": bars[end - 1].event_time.isoformat(),
                        "fill_count": len(result.events),
                        "total_return": str(result.metrics.total_return),
                    }
                )
            mean = (
                sum((Decimal(f["total_return"]) for f in walk_forward), Decimal(0)) / 2
            )
            return {
                **evidence,
                "scope": "SYNTHETIC_LAB_COMPUTED_WALK_FORWARD",
                "control_total_return": str(mean),
                "variant_total_return": str(mean),
                "folds": walk_forward,
                "aggregation": "mean_of_independent_test_windows",
            }

        import_receipt = {}
        authorization = None

        def qualify_and_ingest(connection, dataset, universe, request, identities, bars):
            nonlocal authorization
            stored, receipt, authorization = ingest_synthetic(
                connection, dataset, universe, request, identities, bars,
                directory=tmp_path, database=database,
            )
            import_receipt.update(receipt)
            return stored

        with engine.connect() as connection:
            data = seed(
                connection,
                configuration=settings,
                market=market,
                as_of=datetime(2025, 9, 15, hour, tzinfo=UTC),
                include_quote=True,
                history_minutes=40,
                ingest=qualify_and_ingest,
                backtest_runner=backtest,
                evaluation_payload=evaluation,
            )
            connection.commit()
        assert authorization is not None
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT current_database()")).scalar_one()
                == database
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM market_bars")
                ).scalar_one()
                == 41
            )
            version = connection.execute(
                text(
                    "SELECT immutable,vintage_label FROM dataset_versions WHERE dataset_version_id=:id"
                ),
                {"id": data["dataset_version_id"]},
            ).one()
            assert version.immutable is True and version.vintage_label == "sealed"
            context = PITMarketContextRepository(connection).get(
                data["dataset_version_id"],
                as_of=data["as_of"] - timedelta(minutes=1),
                universe_version_id=data["universe_version_id"],
                instrument_ids=(data["instrument_id"],),
                storage_authorization=authorization,
                authorization_evaluated_at=datetime.now(UTC),
            )
            assert len(context.bars) == 40
            expected_feature = ready_features(context)
            assert expected_feature is not None
            stored = connection.execute(
                text(
                    "SELECT canonical_result FROM research_run_evidence WHERE research_run_id=:id"
                ),
                {"id": data["variant_run_id"]},
            ).scalar_one()
            assert stored == data["canonical_result"]
            folded = connection.execute(
                text(
                    "SELECT canonical_result FROM research_evaluation_results WHERE variant_run_id=:id AND stage='walk_forward'"
                ),
                {"id": data["variant_run_id"]},
            ).scalar_one()
            assert folded["folds"] == walk_forward

        run = create_scheduled_job_run(
            f"paper:{market.value}:{data['strategy_version_id']}:synthetic-chain",
            data["as_of"],
        )
        strategy = SyntheticIndicatorStrategy(run, emit=scenario != "NO_TRADE")
        work = CertifiedResearchPaperWork(
            data["strategy_version_id"],
            market,
            data["classification_id"],
            data["research_decision_id"],
            data["dataset_version_id"],
            CertifiedPaperDefinition(
                data["family"],
                data["code_commit"],
                lambda _: strategy,
                lambda _: ParameterSnapshot(),
            ),
            lab_storage_authorization=authorization,
        )
        registry = PaperJobRegistry([PaperJobDefinition(run.job_key, work)])
        clock = lambda: data["as_of"] + timedelta(minutes=1)
        assert (
            run_paper_once(engine, run, registry, now=clock)
            is PaperCycleOutcome.EXECUTED
        )
        assert (
            run_paper_once(engine, run, registry, now=clock)
            is PaperCycleOutcome.SKIPPED_TERMINAL
        )
        assert len(strategy.calls) == 1 and strategy.features[0] == expected_feature
        with engine.begin() as connection:
            authenticate_successful_paper_run(connection, run)
            authenticate_successful_paper_run(connection, run)
        portfolio = {"status": "UNAVAILABLE"}
        with engine.connect() as connection:
            outcome = connection.execute(
                text(
                    "SELECT outcome FROM paper_certified_outcomes WHERE job_run_id=:id"
                ),
                {"id": run.job_run_id},
            ).scalar_one()
            assert outcome == scenario
            receipts = connection.execute(
                text(
                    "SELECT count(*) FROM audit_events WHERE event_type='PAPER_RUN_RECONCILED' AND entity_id=:id"
                ),
                {"id": str(run.job_run_id)},
            ).scalar_one()
            assert receipts == 1
            instrument = {"instrument": data["instrument_id"]}
            signals = connection.execute(
                text("SELECT state, decision_time FROM signals WHERE instrument_id=:instrument ORDER BY decision_time, signal_id"),
                instrument,
            ).mappings().all()
            orders = connection.execute(
                text("""
                    SELECT o.side, o.quantity, f.quantity AS filled_quantity,
                           f.fill_price, f.transaction_cost, f.filled_at
                    FROM orders o LEFT JOIN fills f ON f.order_id=o.order_id
                    WHERE o.instrument_id=:instrument AND o.environment='PAPER'
                    ORDER BY o.created_at, o.order_id, f.filled_at, f.fill_id
                """),
                instrument,
            ).mappings().all()
            assert len(orders) == int(scenario == "FILLED")
            if scenario == "FILLED":
                ledger = SqlAlchemyPaperPortfolioRepository(connection).load_ledger(
                    UUID(settings["paper_execution"]["portfolio_id"])
                )
                valuation = value_portfolio(
                    ledger, {data["instrument_id"]: Decimal(100)}, clock()
                )
                assert ledger.state.cash == Decimal("799.75996")
                assert ledger.state.positions[data["instrument_id"]].quantity == 2
                assert valuation.equity == Decimal("999.75996")
                assert valuation.commissions == Decimal("0.20004")
                assert valuation.total_pnl == Decimal("-0.24004")
                portfolio = {
                    "status": "AVAILABLE",
                    "currency": currency,
                    "cash": str(valuation.cash),
                    "equity": str(valuation.equity),
                    "commissions": str(valuation.commissions),
                    "pnl": str(valuation.total_pnl),
                    "positions": {
                        str(key): str(value.quantity)
                        for key, value in ledger.state.positions.items()
                    },
                }

        with engine.connect() as connection:
            snapshot = build_dashboard_snapshot(
                connection,
                deployed_commit=source_commit,
                data_classification="DISPOSABLE_LAB",
                expected_database=database,
            )
            assert (
                connection.execute(text("SHOW transaction_read_only")).scalar_one()
                == "on"
            )
        assert snapshot["research"]["run_count"] == 2
        after_research = publish_snapshot()
        assert after_research["research"] == snapshot["research"]
        assert after_research["provenance"] == before_research["provenance"]
        assert datetime.fromisoformat(after_research["generated_at"]) > (
            datetime.fromisoformat(before_research["generated_at"])
        )
        assert snapshot["provenance"]["synthetic_activity"] is True
        assert snapshot["provenance"]["execution_authorized"] is False
        ledger_view = snapshot["projections"]["execution_ledger"]
        market_view = snapshot["projections"]["market_data"]
        assert market_view["bar_count"] == 41
        assert ledger_view["status"] == "AVAILABLE"
        for field in (
            "fills",
            "applied_fills",
            "fill_applications",
            "accounting_receipts",
        ):
            assert ledger_view[field] == int(scenario == "FILLED")
        assert (
            ledger_view["fills_without_application"]
            == ledger_view["applications_without_pnl"]
            == 0
        )
        assert ledger_view["fills_by_market"][market.value] == int(scenario == "FILLED")
        assert research[0].final_state.cash == (
            Decimal("799.75996") if scenario == "FILLED" else Decimal(1000)
        )
        receipt = {
            "technical_indicators": asdict(expected_feature),
            "research_summary": {
                "decisions": len(research[0].decisions),
                "fills": len(research[0].events),
                "total_return": str(research[0].metrics.total_return),
            },
            "scope": "SYNTHETIC_LAB",
            "operational_paper": False,
            "live_enabled": False,
            "independent_production_admission": False,
            "reviewer_authority": "EXPLICIT_TEST_MODEL",
            "release_commit": source_commit,
            "source_commit": source_commit,
            "tested_commit": tested_commit,
            "market": market.value,
            "currency": currency,
            "scenario": scenario,
            "persisted_bars": 41,
            "pit_bars": 40,
            "inputs_sha256": expected_feature.inputs_sha256,
            "manifest_sha256": data["manifest_hash"],
            "reconciliation_receipts": receipts,
            "portfolio": portfolio,
            "simulated_execution": {
                "signals": [dict(row) for row in signals],
                "orders": [dict(row) for row in orders],
            },
            "snapshot": snapshot,
            "synthetic_provider": {
                "display_authorized": import_receipt["display_permitted"],
                "qualification_receipt_sha256": import_receipt["qualification_receipt_sha256"],
                "import_binding_sha256": import_receipt["import_binding_sha256"],
            },
            "dashboard_refresh": {
                "before_research": before_research,
                "after_research": after_research,
            },
            "cost_assumptions": "0.1% commission and2bps slippage; statutory charges not qualified",
            "max_volume_participation": str(SYNTHETIC_VOLUME_PARTICIPATION),
            "strategy_qualification": "NOT_QUALIFIED; synthetic smoke hypothesis only",
            "walk_forward": walk_forward,
            "other_stage_scope": "EXPLICIT_TEST_REVIEW_MODEL_NOT_STAGE_QUALIFICATION",
        }
        raw = json.dumps(
            receipt, sort_keys=True, separators=(",", ":"), default=str
        ).encode()
        directory = Path(os.getenv("HOPE_SYNTHETIC_RECEIPT_DIR", str(tmp_path)))
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"SYNTHETIC_LAB_{market.value}_{scenario}.json"
        target.write_bytes(raw + b"\n")
        print(
            json.dumps(
                {
                    "receipt": target.name,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "scope": "SYNTHETIC_LAB",
                }
            )
        )
    finally:
        try:
            if engine is not None:
                engine.dispose(close=True)
        finally:
            if lifecycle is not None:
                lifecycle.cleanup(expected=database)
            else:
                try:
                    if created:
                        with admin.connect() as connection:
                            connection.exec_driver_sql(f'DROP DATABASE "{database}" WITH (FORCE)')
                finally:
                    admin.dispose(close=True)
