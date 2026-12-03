import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, OperationalError

from hope.application.jobs import JobRunStatus, create_job_run_completion, create_scheduled_job_run
from hope.application.paper import PaperCycleOutcome
from hope.application.paper.context import PaperCycleContext
from hope.application.paper.jobs import PaperStrategyDecisionJob
from hope.application.paper.provenance import paper_decision_inputs_hash
from hope.application.paper.signals import PaperSignalWriter
from hope.domain.signal.models import Signal, SignalType
from hope.domain.strategy.models import ParameterSnapshot, Strategy
from hope.infrastructure.paper_runtime import (
    DurableUniversePaperStrategyDecision,
    PaperMarketDataFreshnessPolicy,
    PaperJobDefinition,
    PaperJobRegistry,
    run_paper_once,
)
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.postgres.migrations import apply_migrations
from hope.infrastructure.repositories.jobs import SqlAlchemyJobRunRepository
from hope.infrastructure.repositories.market_contexts import PITMarketContextRepository
from hope.infrastructure.repositories.paper_control import SqlAlchemyPaperEnvironmentControlRepository
from hope.infrastructure.repositories.paper_signals import SqlAlchemyPaperSignalRepository
from hope.infrastructure.repositories.universe_snapshots import UniverseSnapshotRepository
from hope.infrastructure.scheduling.paper import _preflight_due_paper_job_states
from hope.infrastructure.repositories.market_data_finalizer import (
    SqlAlchemyMarketDataVersionFinalizer,
)
from hope.infrastructure.repositories.market_data_manifest import (
    SqlAlchemyMarketDataCoverageManifestRepository,
)


UTC = timezone.utc


class _Parameters(ParameterSnapshot):
    pass


class _NoTradeStrategy(Strategy):
    name = "paper-one-shot-no-trade"
    version = "v1"

    def __init__(self) -> None:
        self.calls = []

    def generate_signals(
        self,
        market_context,
        universe,
        universe_members,
        parameters,
        inputs_hash,
    ):
        self.calls.append(
            (market_context, universe, universe_members, parameters, inputs_hash)
        )
        return ()


class _DuplicateSignalStrategy(Strategy):
    name = "paper-one-shot-duplicate-signal"
    version = "v1"

    def __init__(self) -> None:
        self.calls = []
        self.signal = None

    def generate_signals(
        self,
        market_context,
        universe,
        universe_members,
        parameters,
        inputs_hash,
    ):
        self.calls.append(
            (market_context, universe, universe_members, parameters, inputs_hash)
        )
        signal = Signal(
            signal_id=uuid4(),
            instrument_id=universe_members[0].instrument_id,
            strategy_version=self.version,
            decision_time=market_context.as_of,
            signal_type=SignalType.ENTRY,
            conviction=Decimal("0.5"),
            inputs_hash=inputs_hash,
        )
        self.signal = signal
        return (signal, signal)


def _engine():
    url = os.getenv("HOPE_DATABASE_URL")
    if not url:
        pytest.skip("HOPE_DATABASE_URL is not configured")
    return create_engine(url)


def _prepare_job(engine, job_run) -> None:
    migrations_dir = Path(__file__).parents[2] / "migrations"
    with engine.begin() as connection:
        apply_migrations(connection, migrations_dir)
        connection.execute(
            text("DELETE FROM job_runs WHERE job_key = :job_key AND scheduled_for = :scheduled_for"),
            {"job_key": job_run.job_key, "scheduled_for": job_run.scheduled_for},
        )


def _insert_durable_decision_inputs(
    engine,
    as_of,
    *,
    member_valid_to=None,
    second_bar_effective_time=None,
    second_bar_ingestion_time=None,
):
    universe_id = uuid4()
    universe_version_id = uuid4()
    instrument_id = uuid4()
    dataset_id = uuid4()
    dataset_version_id = uuid4()
    source_symbol = f"PAPER-{instrument_id}"
    requests = tuple(
        MarketDataRequest(
            source="TEST",
            source_symbols=(source_symbol,),
            start=event_time,
            end=event_time + timedelta(minutes=1),
            interval=timedelta(minutes=1),
        )
        for event_time in (as_of - timedelta(minutes=5), as_of - timedelta(minutes=2))
    )
    identity_map = {("TEST", source_symbol): instrument_id}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO instruments(instrument_id, canonical_symbol, exchange, status) "
                "VALUES (:instrument_id, :symbol, 'TEST', 'ACTIVE')"
            ),
            {"instrument_id": instrument_id, "symbol": source_symbol},
        )
        connection.execute(
            text("INSERT INTO universes(universe_id, name) VALUES (:universe_id, :name)"),
            {"universe_id": universe_id, "name": f"paper-{universe_id}"},
        )
        connection.execute(
            text(
                "INSERT INTO universe_versions("
                "universe_version_id, universe_id, version, pit_certified, declared_member_count"
                ") VALUES (:version_id, :universe_id, 'v1', TRUE, 1)"
            ),
            {"version_id": universe_version_id, "universe_id": universe_id},
        )
        connection.execute(
            text(
                "INSERT INTO universe_members("
                "universe_version_id, instrument_id, valid_to"
                ") VALUES (:version_id, :instrument_id, :valid_to)"
            ),
            {
                "version_id": universe_version_id,
                "instrument_id": instrument_id,
                "valid_to": member_valid_to,
            },
        )
        connection.execute(
            text(
                "INSERT INTO datasets(dataset_id, name, source, pit_certified) "
                "VALUES (:dataset_id, :name, 'TEST', TRUE)"
            ),
            {"dataset_id": dataset_id, "name": f"paper-{dataset_id}"},
        )
        connection.execute(
            text(
                "INSERT INTO dataset_versions("
                "dataset_version_id, dataset_id, version, vintage_label, immutable"
                ") VALUES (:dataset_version_id, :dataset_id, 'v1', 'staging', FALSE)"
            ),
            {"dataset_version_id": dataset_version_id, "dataset_id": dataset_id},
        )
        SqlAlchemyMarketDataCoverageManifestRepository(connection).declare(
            dataset_version_id,
            universe_version_id,
            requests,
            identity_map=identity_map,
        )
        connection.execute(
            text(
                "INSERT INTO market_bars("
                "dataset_version_id, instrument_id, event_time, available_time, ingestion_time, "
                "open, high, low, close, volume"
                ") VALUES ("
                ":dataset_version_id, :instrument_id, :event_time, :available_time, :ingestion_time, "
                "100, 101, 99, 100, 1000"
                ")"
            ),
            {
                "dataset_version_id": dataset_version_id,
                "instrument_id": instrument_id,
                "event_time": as_of - timedelta(minutes=5),
                "available_time": as_of - timedelta(minutes=4),
                "ingestion_time": as_of - timedelta(minutes=3),
            },
        )
        connection.execute(
            text(
                "INSERT INTO market_bars("
                "dataset_version_id, instrument_id, event_time, available_time, ingestion_time, "
                "effective_time, open, high, low, close, volume"
                ") VALUES ("
                ":dataset_version_id, :instrument_id, :event_time, :available_time, :ingestion_time, "
                ":effective_time, 999, 999, 999, 999, 1000"
                ")"
            ),
            {
                "dataset_version_id": dataset_version_id,
                "instrument_id": instrument_id,
                "event_time": as_of - timedelta(minutes=2),
                "available_time": as_of - timedelta(minutes=1),
                "ingestion_time": second_bar_ingestion_time or as_of + timedelta(minutes=1),
                "effective_time": second_bar_effective_time,
            },
        )
        SqlAlchemyMarketDataVersionFinalizer(connection).finalize(
            dataset_version_id,
            requests,
            identity_map=identity_map,
        )
    return universe_id, universe_version_id, instrument_id, dataset_version_id


@pytest.mark.integration
def test_run_paper_once_commits_successful_terminal_state() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-success",
        datetime(2026, 9, 10, 13, 30, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    completed_at = job_run.scheduled_for + timedelta(minutes=1)
    calls = []
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                lambda runtime: calls.append(runtime.cycle.job_run.job_run_id),
            )
        ]
    )

    outcome = run_paper_once(
        engine,
        job_run,
        registry,
        now=lambda: completed_at,
    )

    assert outcome is PaperCycleOutcome.EXECUTED
    assert calls == [job_run.job_run_id]
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.SUCCEEDED
        assert record.completed_at == completed_at
        assert record.failure_code is None


@pytest.mark.integration
def test_run_paper_once_commits_failed_terminal_state_before_reraising() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-failure",
        datetime(2026, 9, 10, 13, 31, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    completed_at = job_run.scheduled_for + timedelta(minutes=1)
    calls = []

    def fail(runtime) -> None:
        calls.append(runtime.cycle.job_run.job_run_id)
        raise ValueError("paper-one-shot-boom")

    registry = PaperJobRegistry([PaperJobDefinition(job_run.job_key, fail)])

    with pytest.raises(ValueError, match="paper-one-shot-boom"):
        run_paper_once(engine, job_run, registry, now=lambda: completed_at)

    assert calls == [job_run.job_run_id]
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.FAILED
        assert record.completed_at == completed_at
        assert record.failure_code == "ValueError"

    outcome = run_paper_once(
        engine,
        job_run,
        registry,
        now=lambda: completed_at + timedelta(minutes=1),
    )
    assert outcome is PaperCycleOutcome.SKIPPED_TERMINAL
    assert calls == [job_run.job_run_id]


@pytest.mark.integration
def test_run_paper_once_rejects_unregistered_job_before_lifecycle_claim() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-unregistered",
        datetime(2026, 9, 10, 13, 32, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)

    with pytest.raises(RuntimeError, match="PAPER_JOB_NOT_REGISTERED"):
        run_paper_once(
            engine,
            job_run,
            PaperJobRegistry([]),
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None


@pytest.mark.integration
def test_durable_strategy_decision_loads_exact_universe_and_pit_market_data() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-durable-inputs",
        datetime(2026, 9, 10, 13, 33, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    universe_id, universe_version_id, instrument_id, dataset_version_id = (
        _insert_durable_decision_inputs(engine, job_run.scheduled_for)
    )

    strategy = _NoTradeStrategy()
    parameters = _Parameters()
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                DurableUniversePaperStrategyDecision(
                    strategy,
                    dataset_version_id,
                    job_run.scheduled_for,
                    universe_version_id,
                    parameters,
                    PaperMarketDataFreshnessPolicy(timedelta(minutes=5)),
                ),
            )
        ]
    )

    outcome = run_paper_once(
        engine,
        job_run,
        registry,
        now=lambda: job_run.scheduled_for + timedelta(minutes=1),
    )

    assert outcome is PaperCycleOutcome.EXECUTED
    assert len(strategy.calls) == 1
    market_context, universe, members, received_parameters, inputs_hash = strategy.calls[0]
    assert market_context.as_of == job_run.scheduled_for
    assert len(market_context.bars) == 1
    assert market_context.bars[0].instrument_id == str(instrument_id)
    assert str(market_context.bars[0].close) == "100"
    assert market_context.bars[0].ingestion_time <= job_run.scheduled_for
    assert universe.universe_id == universe_id
    assert universe.version == "v1"
    assert universe.pit_certified is True
    assert universe.declared_member_count == 1
    assert tuple(member.instrument_id for member in members) == (instrument_id,)
    assert received_parameters is parameters
    assert len(inputs_hash) == 64
    with engine.connect() as connection:
        durable_snapshot = UniverseSnapshotRepository(connection).get(
            universe_version_id
        )
        assert durable_snapshot is not None
        assert inputs_hash == paper_decision_inputs_hash(
            strategy,
            market_context,
            durable_snapshot,
            parameters,
            dataset_version_id=dataset_version_id,
            market_data_max_age=timedelta(minutes=5),
        )
        assert inputs_hash != paper_decision_inputs_hash(
            strategy,
            market_context,
            durable_snapshot,
            parameters,
            dataset_version_id=dataset_version_id,
            market_data_max_age=timedelta(minutes=6),
        )
        decision = connection.execute(
            text(
                "SELECT job_run_id, strategy_version, decision_time, inputs_hash "
                "FROM paper_no_trade_decisions WHERE decision_id=:id"
            ),
            {"id": job_run.job_run_id},
        ).mappings().one()
        assert decision["job_run_id"] == job_run.job_run_id
        assert decision["strategy_version"] == strategy.version
        assert decision["decision_time"] == job_run.scheduled_for
        assert decision["inputs_hash"] == inputs_hash
        effect = connection.execute(
            text(
                "SELECT effect_type, entity_id, payload_hash FROM paper_effects "
                "WHERE job_run_id=:id"
            ),
            {"id": job_run.job_run_id},
        ).mappings().one()
        assert effect["effect_type"] == "NO_TRADE"
        assert effect["entity_id"] == job_run.job_run_id
        assert effect["payload_hash"] != inputs_hash
        assert len(effect["payload_hash"]) == 64

    # Restart authentication must recognize the explicit no-trade proof and
    # must not replay strategy generation.
    assert run_paper_once(
        engine,
        job_run,
        registry,
        now=lambda: job_run.scheduled_for + timedelta(minutes=2),
    ) is PaperCycleOutcome.SKIPPED_TERMINAL
    assert len(strategy.calls) == 1

    with pytest.raises(IntegrityError, match="PAPER_NO_TRADE_IMMUTABLE"):
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE paper_no_trade_decisions SET strategy_version='tampered' "
                    "WHERE decision_id=:id"
                ),
                {"id": job_run.job_run_id},
            )


@pytest.mark.integration
def test_direct_strategy_decision_cannot_substitute_dataset_identity_before_claim() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-direct-unbound-dataset",
        datetime(2026, 10, 15, 14, 4, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, instrument_id, dataset_version_id = (
        _insert_durable_decision_inputs(engine, job_run.scheduled_for)
    )
    with engine.connect() as connection:
        universe = UniverseSnapshotRepository(connection).get(universe_version_id)
        assert universe is not None
        market_context = PITMarketContextRepository(connection).get(
            dataset_version_id,
            as_of=job_run.scheduled_for,
            universe_version_id=universe_version_id,
            instrument_ids=(instrument_id,),
        )

    with pytest.raises(
        ValueError,
        match="PAPER_REGISTERED_STRATEGY_REQUIRES_DURABLE_BINDING",
    ):
        PaperJobDefinition(
            job_run.job_key,
            PaperStrategyDecisionJob(
                _NoTradeStrategy(),
                market_context,
                universe,
                _Parameters(),
                timedelta(minutes=5),
                dataset_version_id=uuid4(),
            ),
        )

    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None
    engine.dispose()


@pytest.mark.integration
def test_runtime_proxy_cannot_bypass_durable_strategy_binding() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-wrapped-unbound-dataset",
        datetime(2026, 10, 15, 14, 4, 30, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, instrument_id, dataset_version_id = (
        _insert_durable_decision_inputs(engine, job_run.scheduled_for)
    )
    with engine.connect() as connection:
        universe = UniverseSnapshotRepository(connection).get(universe_version_id)
        assert universe is not None
        market_context = PITMarketContextRepository(connection).get(
            dataset_version_id,
            as_of=job_run.scheduled_for,
            universe_version_id=universe_version_id,
            instrument_ids=(instrument_id,),
        )

    strategy = _NoTradeStrategy()
    decision = PaperStrategyDecisionJob(
        strategy,
        market_context,
        universe,
        _Parameters(),
        timedelta(minutes=5),
        dataset_version_id=uuid4(),
    )

    class _RuntimeProxy:
        def __init__(self, runtime):
            self._runtime = runtime

        def __getattr__(self, name):
            return getattr(self._runtime, name)

    registry = PaperJobRegistry([
        PaperJobDefinition(
            job_run.job_key,
            lambda runtime: decision(_RuntimeProxy(runtime)),
        )
    ])

    with pytest.raises(
        RuntimeError,
        match="PAPER_STRATEGY_DECISION_REQUIRES_DURABLE_BINDING",
    ):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert strategy.calls == []
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.FAILED
        assert connection.execute(
            text("SELECT count(*) FROM paper_effects WHERE job_run_id=:job_run_id"),
            {"job_run_id": job_run.job_run_id},
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM paper_no_trade_decisions WHERE job_run_id=:job_run_id"),
            {"job_run_id": job_run.job_run_id},
        ).scalar_one() == 0
    engine.dispose()


@pytest.mark.integration
def test_replaced_strategy_inputs_cannot_reuse_durable_binding() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-replaced-bound-inputs",
        datetime(2026, 10, 15, 14, 4, 45, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, instrument_id, dataset_version_id = (
        _insert_durable_decision_inputs(engine, job_run.scheduled_for)
    )
    with engine.connect() as connection:
        universe = UniverseSnapshotRepository(connection).get(universe_version_id)
        assert universe is not None
        market_context = PITMarketContextRepository(connection).get(
            dataset_version_id,
            as_of=job_run.scheduled_for,
            universe_version_id=universe_version_id,
            instrument_ids=(instrument_id,),
        )

    strategy = _NoTradeStrategy()
    decision = PaperStrategyDecisionJob._from_durable_binding(
        strategy,
        market_context,
        universe,
        _Parameters(),
        timedelta(minutes=5),
        dataset_version_id,
    )
    substituted = replace(decision, dataset_version_id=uuid4())
    registry = PaperJobRegistry([
        PaperJobDefinition(
            job_run.job_key,
            lambda runtime: substituted(runtime),
        )
    ])

    with pytest.raises(
        RuntimeError,
        match="PAPER_STRATEGY_DECISION_REQUIRES_DURABLE_BINDING",
    ):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert strategy.calls == []
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.FAILED
        assert connection.execute(
            text("SELECT count(*) FROM paper_effects WHERE job_run_id=:job_run_id"),
            {"job_run_id": job_run.job_run_id},
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM paper_no_trade_decisions WHERE job_run_id=:job_run_id"),
            {"job_run_id": job_run.job_run_id},
        ).scalar_one() == 0
    engine.dispose()


@pytest.mark.integration
def test_durable_strategy_decision_cannot_bypass_market_data_freshness() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-direct-stale-inputs",
        datetime(2026, 10, 15, 14, 5, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, _, dataset_version_id = (
        _insert_durable_decision_inputs(engine, job_run.scheduled_for)
    )

    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                DurableUniversePaperStrategyDecision(
                    strategy,
                    dataset_version_id,
                    job_run.scheduled_for,
                    universe_version_id,
                    _Parameters(),
                    PaperMarketDataFreshnessPolicy(timedelta(minutes=4)),
                ),
            )
        ]
    )

    with pytest.raises(RuntimeError, match="PAPER_MARKET_DATA_STALE"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert strategy.calls == []
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is None
        assert connection.execute(
            text("SELECT count(*) FROM paper_effects WHERE job_run_id=:id"),
            {"id": job_run.job_run_id},
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM paper_no_trade_decisions WHERE job_run_id=:id"),
            {"id": job_run.job_run_id},
        ).scalar_one() == 0
    engine.dispose()


@pytest.mark.integration
def test_durable_strategy_rejects_duplicate_signal_ids_atomically() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-duplicate-signal",
        datetime(2026, 10, 15, 14, 0, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, _, dataset_version_id = _insert_durable_decision_inputs(
        engine,
        job_run.scheduled_for,
    )
    strategy = _DuplicateSignalStrategy()
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                DurableUniversePaperStrategyDecision(
                    strategy,
                    dataset_version_id,
                    job_run.scheduled_for,
                    universe_version_id,
                    _Parameters(),
                    PaperMarketDataFreshnessPolicy(timedelta(minutes=5)),
                ),
            ),
        ]
    )

    with pytest.raises(ValueError, match="PAPER_STRATEGY_DUPLICATE_SIGNAL_ID"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert len(strategy.calls) == 1
    assert strategy.signal is not None
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.FAILED
        assert record.failure_code == "ValueError"
        assert connection.execute(
            text("SELECT count(*) FROM paper_effects WHERE job_run_id=:run_id"),
            {"run_id": job_run.job_run_id},
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM signals WHERE signal_id=:signal_id"),
            {"signal_id": strategy.signal.signal_id},
        ).scalar_one() == 0
    engine.dispose()


@pytest.mark.integration
def test_durable_strategy_excludes_expired_member_and_its_bars() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-expired-universe-member",
        datetime(2026, 10, 14, 13, 35, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, instrument_id, dataset_version_id = (
        _insert_durable_decision_inputs(
            engine,
            job_run.scheduled_for,
            member_valid_to=job_run.scheduled_for - timedelta(minutes=1),
        )
    )
    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry([
        PaperJobDefinition(
            job_run.job_key,
            DurableUniversePaperStrategyDecision(
                strategy, dataset_version_id, job_run.scheduled_for,
                universe_version_id, _Parameters(),
                PaperMarketDataFreshnessPolicy(timedelta(minutes=5)),
            ),
        )
    ])

    assert run_paper_once(
        engine, job_run, registry,
        now=lambda: job_run.scheduled_for + timedelta(minutes=1),
    ) is PaperCycleOutcome.EXECUTED
    assert len(strategy.calls) == 1
    context, _, members, _, _ = strategy.calls[0]
    assert context.bars == ()
    assert members == ()
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.SUCCEEDED
        assert connection.execute(
            text(
                "SELECT count(*) FROM market_bars "
                "WHERE dataset_version_id=:dataset_version_id "
                "AND instrument_id=:instrument_id"
            ),
            {
                "dataset_version_id": dataset_version_id,
                "instrument_id": instrument_id,
            },
        ).scalar_one() == 2
    engine.dispose()


@pytest.mark.integration
def test_durable_strategy_excludes_future_effective_bar_from_sealed_postgres() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-future-effective-bar",
        datetime(2026, 10, 14, 13, 40, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, instrument_id, dataset_version_id = (
        _insert_durable_decision_inputs(
            engine,
            job_run.scheduled_for,
            second_bar_effective_time=job_run.scheduled_for + timedelta(microseconds=1),
            second_bar_ingestion_time=job_run.scheduled_for - timedelta(seconds=30),
        )
    )
    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry([
        PaperJobDefinition(
            job_run.job_key,
            DurableUniversePaperStrategyDecision(
                strategy, dataset_version_id, job_run.scheduled_for,
                universe_version_id, _Parameters(),
                PaperMarketDataFreshnessPolicy(timedelta(minutes=5)),
            ),
        )
    ])

    assert run_paper_once(
        engine, job_run, registry,
        now=lambda: job_run.scheduled_for + timedelta(minutes=1),
    ) is PaperCycleOutcome.EXECUTED
    assert len(strategy.calls) == 1
    context = strategy.calls[0][0]
    assert len(context.bars) == 1
    assert context.bars[0].instrument_id == str(instrument_id)
    assert context.bars[0].close == Decimal("100")
    assert context.bars[0].event_time == job_run.scheduled_for - timedelta(minutes=5)
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.SUCCEEDED
        assert connection.execute(
            text("SELECT count(*) FROM market_bars WHERE dataset_version_id=:id"),
            {"id": dataset_version_id},
        ).scalar_one() == 2
        visible_close = connection.execute(
            text(
                "SELECT close FROM hope_pit_market_bars(:id, :as_of) "
                "WHERE instrument_id=:instrument_id"
            ),
            {
                "id": dataset_version_id,
                "as_of": job_run.scheduled_for,
                "instrument_id": instrument_id,
            },
        ).scalar_one()
        assert visible_close == Decimal("100")
    engine.dispose()


@pytest.mark.integration
def test_future_effective_bar_cannot_bypass_paper_freshness_gate() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-future-effective-stale",
        datetime(2026, 10, 14, 13, 41, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, _, dataset_version_id = (
        _insert_durable_decision_inputs(
            engine,
            job_run.scheduled_for,
            second_bar_effective_time=job_run.scheduled_for + timedelta(seconds=1),
            second_bar_ingestion_time=job_run.scheduled_for - timedelta(seconds=30),
        )
    )
    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry([
        PaperJobDefinition(
            job_run.job_key,
            DurableUniversePaperStrategyDecision(
                strategy, dataset_version_id, job_run.scheduled_for,
                universe_version_id, _Parameters(),
                PaperMarketDataFreshnessPolicy(timedelta(minutes=4)),
            ),
        )
    ])

    with pytest.raises(RuntimeError, match="PAPER_MARKET_DATA_STALE"):
        run_paper_once(
            engine, job_run, registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )
    assert strategy.calls == []
    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None
    engine.dispose()


@pytest.mark.integration
def test_durable_strategy_decision_missing_universe_fails_before_lifecycle_claim() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-missing-durable-universe",
        datetime(2026, 9, 10, 13, 34, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                DurableUniversePaperStrategyDecision(
                    strategy,
                    uuid4(),
                    job_run.scheduled_for,
                    uuid4(),
                    _Parameters(),
                    PaperMarketDataFreshnessPolicy(timedelta(minutes=5)),
                ),
            )
        ]
    )

    with pytest.raises(RuntimeError, match="PAPER_DURABLE_DECISION_UNIVERSE_NOT_FOUND"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert strategy.calls == []
    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None


@pytest.mark.integration
def test_durable_strategy_decision_missing_dataset_fails_before_lifecycle_claim() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-missing-dataset",
        datetime(2026, 9, 10, 13, 35, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, _, _ = _insert_durable_decision_inputs(engine, job_run.scheduled_for)
    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                DurableUniversePaperStrategyDecision(
                    strategy,
                    uuid4(),
                    job_run.scheduled_for,
                    universe_version_id,
                    _Parameters(),
                    PaperMarketDataFreshnessPolicy(timedelta(minutes=5)),
                ),
            )
        ]
    )

    with pytest.raises(RuntimeError, match="PIT_MARKET_CONTEXT_DATASET_VERSION_NOT_FOUND"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert strategy.calls == []
    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None




@pytest.mark.integration
def test_durable_strategy_rejects_historically_fresh_context_before_schedule() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-historically-fresh-context",
        datetime(2026, 10, 14, 14, 30, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    historical_as_of = job_run.scheduled_for - timedelta(hours=1)
    _, universe_version_id, _, dataset_version_id = _insert_durable_decision_inputs(
        engine,
        historical_as_of,
    )
    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                DurableUniversePaperStrategyDecision(
                    strategy,
                    dataset_version_id,
                    historical_as_of,
                    universe_version_id,
                    _Parameters(),
                    PaperMarketDataFreshnessPolicy(timedelta(minutes=5)),
                ),
            )
        ]
    )

    with pytest.raises(ValueError, match="PAPER_DECISION_BEFORE_JOB_SCHEDULE"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert strategy.calls == []
    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.FAILED
        assert record.failure_code == "ValueError"
        assert connection.execute(
            text("SELECT count(*) FROM paper_effects WHERE job_run_id=:run_id"),
            {"run_id": job_run.job_run_id},
        ).scalar_one() == 0
    engine.dispose()


@pytest.mark.integration
def test_durable_strategy_decision_fails_closed_on_stale_market_data_before_claim() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-stale-market-data",
        datetime(2026, 9, 10, 13, 35, 30, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    _, universe_version_id, _, dataset_version_id = _insert_durable_decision_inputs(
        engine,
        job_run.scheduled_for,
    )
    strategy = _NoTradeStrategy()
    registry = PaperJobRegistry(
        [
            PaperJobDefinition(
                job_run.job_key,
                DurableUniversePaperStrategyDecision(
                    strategy,
                    dataset_version_id,
                    job_run.scheduled_for,
                    universe_version_id,
                    _Parameters(),
                    PaperMarketDataFreshnessPolicy(timedelta(minutes=4)),
                ),
            )
        ]
    )

    with pytest.raises(RuntimeError, match="PAPER_MARKET_DATA_STALE"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert strategy.calls == []
    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None


@pytest.mark.integration
def test_paper_environment_control_transition_is_serialized_and_conflict_safe() -> None:
    engine = _engine()
    migrations_dir = Path(__file__).parents[2] / "migrations"
    with engine.begin() as connection:
        apply_migrations(connection, migrations_dir)
        repository = SqlAlchemyPaperEnvironmentControlRepository(connection)
        if repository.current_state() == "HALTED":
            repository.transition("HALTED", "RUNNING", "TEST_PREPARE_RUNNING", actor="TEST_OPERATOR")

        halt_sequence = repository.transition("RUNNING", "HALTED", "TEST_SERIALIZED_HALT", actor="TEST_OPERATOR")
        assert halt_sequence > 0
        assert repository.current_state() == "HALTED"
        attribution = connection.execute(
            text(
                "SELECT actor, database_principal "
                "FROM paper_environment_control_events "
                "WHERE control_sequence = :control_sequence"
            ),
            {"control_sequence": halt_sequence},
        ).one()
        assert attribution.actor == "TEST_OPERATOR"
        assert attribution.database_principal == connection.execute(
            text("SELECT session_user")
        ).scalar_one()

        with pytest.raises(
            RuntimeError,
            match="PAPER_ENVIRONMENT_CONTROL_TRANSITION_CONFLICT",
        ):
            repository.transition("RUNNING", "HALTED", "TEST_STALE_OPERATOR_STATE", actor="TEST_OPERATOR")

        resume_sequence = repository.transition("HALTED", "RUNNING", "TEST_SERIALIZED_RESUME", actor="TEST_OPERATOR")
        assert resume_sequence > halt_sequence
        assert repository.current_state() == "RUNNING"


@pytest.mark.integration
def test_paper_environment_control_transition_uses_transaction_advisory_lock() -> None:
    engine = _engine()
    migrations_dir = Path(__file__).parents[2] / "migrations"

    first = engine.connect()
    second = engine.connect()
    first_tx = first.begin()
    second_tx = second.begin()
    try:
        apply_migrations(first, migrations_dir)
        first_repo = SqlAlchemyPaperEnvironmentControlRepository(first)
        if first_repo.current_state() == "HALTED":
            first_repo.transition("HALTED", "RUNNING", "TEST_PREPARE_RUNNING", actor="TEST_OPERATOR")

        first_repo.transition("RUNNING", "HALTED", "TEST_HOLD_CONTROL_LOCK", actor="TEST_OPERATOR")

        second.execute(text("SET LOCAL lock_timeout = '100ms'"))
        second_repo = SqlAlchemyPaperEnvironmentControlRepository(second)
        with pytest.raises(OperationalError):
            second_repo.transition("RUNNING", "HALTED", "TEST_CONCURRENT_STALE_HALT", actor="TEST_OPERATOR")
    finally:
        second_tx.rollback()
        first_tx.rollback()
        second.close()
        first.close()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("expected_state", "new_state", "reason", "error"),
    [
        ("RUNNING", "RUNNING", "NOOP", "PAPER_ENVIRONMENT_CONTROL_NOOP_TRANSITION"),
        ("BROKEN", "HALTED", "BAD", "PAPER_ENVIRONMENT_CONTROL_STATE_UNSUPPORTED"),
        ("RUNNING", "BROKEN", "BAD", "PAPER_ENVIRONMENT_CONTROL_STATE_UNSUPPORTED"),
        ("RUNNING", "HALTED", "", "PAPER_ENVIRONMENT_CONTROL_REASON_REQUIRED"),
        ("RUNNING", "HALTED", " padded ", "PAPER_ENVIRONMENT_CONTROL_REASON_NOT_CANONICAL"),
    ],
)
def test_paper_environment_control_transition_rejects_invalid_operator_input(
    expected_state: str,
    new_state: str,
    reason: str,
    error: str,
) -> None:
    engine = _engine()
    migrations_dir = Path(__file__).parents[2] / "migrations"
    with engine.begin() as connection:
        apply_migrations(connection, migrations_dir)
        repository = SqlAlchemyPaperEnvironmentControlRepository(connection)
        with pytest.raises((ValueError, RuntimeError), match=error):
            repository.transition(
                expected_state,
                new_state,
                reason,
                actor="TEST_OPERATOR",
            )


@pytest.mark.integration
def test_paper_environment_control_transition_requires_canonical_actor() -> None:
    engine = _engine()
    migrations_dir = Path(__file__).parents[2] / "migrations"
    with engine.begin() as connection:
        apply_migrations(connection, migrations_dir)
        repository = SqlAlchemyPaperEnvironmentControlRepository(connection)
        current = repository.current_state()
        new_state = "HALTED" if current == "RUNNING" else "RUNNING"

        with pytest.raises(ValueError, match="PAPER_ENVIRONMENT_CONTROL_ACTOR_REQUIRED"):
            repository.transition(current, new_state, "TEST_ACTOR_REQUIRED", actor="")

        with pytest.raises(
            ValueError,
            match="PAPER_ENVIRONMENT_CONTROL_ACTOR_NOT_CANONICAL",
        ):
            repository.transition(
                current,
                new_state,
                "TEST_ACTOR_CANONICAL",
                actor=" padded ",
            )


@pytest.mark.integration
def test_run_paper_once_fails_closed_when_environment_is_halted_before_claim() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-environment-halt",
        datetime(2026, 9, 10, 13, 35, 45, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)

    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO paper_environment_control_events(state, reason) "
                "VALUES ('HALTED', 'TEST_GLOBAL_HALT')"
            )
        )

    registry = PaperJobRegistry(
        [PaperJobDefinition(job_run.job_key, lambda runtime: None)]
    )

    with pytest.raises(RuntimeError, match="PAPER_ENVIRONMENT_HALTED"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None
        connection.execute(
            text(
                "INSERT INTO paper_environment_control_events(state, reason) "
                "VALUES ('RUNNING', 'TEST_RESUME_AFTER_HALT')"
            )
        )
        connection.commit()


@pytest.mark.integration
def test_run_paper_once_rolls_back_claim_when_success_terminalization_is_invalid() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-invalid-success-terminalization",
        datetime(2026, 9, 10, 13, 36, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    registry = PaperJobRegistry(
        [PaperJobDefinition(job_run.job_key, lambda runtime: None)]
    )

    with pytest.raises(ValueError, match="JOB_COMPLETION_TIME_MUST_BE_TIMEZONE_AWARE"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: datetime(2026, 9, 10, 13, 37),
        )

    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None


@pytest.mark.integration
def test_run_paper_once_rolls_back_claim_when_failure_terminalization_is_invalid() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-one-shot-invalid-failure-terminalization",
        datetime(2026, 9, 10, 13, 38, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)

    def fail(_runtime) -> None:
        raise ValueError("paper-work-failed")

    registry = PaperJobRegistry([PaperJobDefinition(job_run.job_key, fail)])

    with pytest.raises(ValueError, match="JOB_COMPLETION_TIME_MUST_BE_TIMEZONE_AWARE"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: datetime(2026, 9, 10, 13, 39),
        )

    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) is None


@pytest.mark.integration
def test_scheduler_preflight_rejects_persisted_incomplete_claim() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        "paper-scheduler-stranded-claim",
        datetime(2026, 9, 10, 13, 38, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)

    with engine.begin() as connection:
        repository = SqlAlchemyJobRunRepository(connection)
        assert repository.claim(job_run) is True

    with pytest.raises(RuntimeError, match="PAPER_JOB_INCOMPLETE_PRIOR_CLAIM"):
        _preflight_due_paper_job_states(engine, [job_run])


@pytest.mark.integration
def test_scheduler_preflight_acknowledges_authenticated_signal_stage() -> None:
    engine = _engine()
    job_run = create_scheduled_job_run(
        f"paper-scheduler-terminal-partial-{uuid4()}",
        datetime(2026, 10, 14, 8, 15, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    instrument_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO instruments("
                "instrument_id, canonical_symbol, exchange, status"
                ") VALUES (:id, :symbol, 'TEST', 'ACTIVE')"
            ),
            {
                "id": instrument_id,
                "symbol": f"TERMINAL-PARTIAL-{str(instrument_id)[:8]}",
            },
        )

    def write_partial_terminal_effect(runtime) -> None:
        signal = Signal(
            signal_id=runtime.cycle.signal_id(
                instrument_id=instrument_id,
                strategy_version="terminal-partial-v1",
                decision_time=job_run.scheduled_for,
                signal_type=SignalType.ENTRY,
                conviction=Decimal("0.75"),
                inputs_hash="f" * 64,
            ),
            instrument_id=instrument_id,
            strategy_version="terminal-partial-v1",
            decision_time=job_run.scheduled_for,
            signal_type=SignalType.ENTRY,
            conviction=Decimal("0.75"),
            inputs_hash="f" * 64,
        )
        assert runtime.record_signal(signal) is True

    registry = PaperJobRegistry(
        [PaperJobDefinition(job_run.job_key, write_partial_terminal_effect)]
    )
    assert run_paper_once(
        engine,
        job_run,
        registry,
        now=lambda: job_run.scheduled_for + timedelta(minutes=1),
    ) is PaperCycleOutcome.EXECUTED

    _preflight_due_paper_job_states(engine, [job_run])

    # A verified decision-stage SIGNAL is terminal and must not be replayed.
    assert run_paper_once(
        engine,
        job_run,
        registry,
        now=lambda: job_run.scheduled_for + timedelta(minutes=2),
    ) is PaperCycleOutcome.SKIPPED_TERMINAL

    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.SUCCEEDED
        assert connection.execute(
            text("SELECT count(*) FROM paper_effects WHERE job_run_id=:run_id"),
            {"run_id": job_run.job_run_id},
        ).scalar_one() == 1
    engine.dispose()


@pytest.mark.integration
def test_failed_paper_work_rolls_back_partial_signal_and_effect_before_terminalizing() -> None:
    """A FAILED one-shot job must never commit execution effects from its failed attempt."""
    engine = _engine()
    job_run = create_scheduled_job_run(
        f"paper-one-shot-partial-effect-{uuid4()}",
        datetime(2026, 10, 14, 4, 20, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    instrument_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO instruments("
                "instrument_id, canonical_symbol, exchange, status"
                ") VALUES (:id, :symbol, 'TEST', 'ACTIVE')"
            ),
            {"id": instrument_id, "symbol": f"FAIL-ROLLBACK-{str(instrument_id)[:8]}"},
        )

    calls = []

    def write_then_fail(runtime) -> None:
        calls.append(job_run.job_run_id)
        signal = Signal(
            signal_id=runtime.cycle.signal_id(
                instrument_id=instrument_id,
                strategy_version="failure-savepoint-v1",
                decision_time=job_run.scheduled_for,
                signal_type=SignalType.ENTRY,
                conviction=Decimal("0.75"),
                inputs_hash="e" * 64,
            ),
            instrument_id=instrument_id,
            strategy_version="failure-savepoint-v1",
            decision_time=job_run.scheduled_for,
            signal_type=SignalType.ENTRY,
            conviction=Decimal("0.75"),
            inputs_hash="e" * 64,
        )
        assert runtime.record_signal(signal) is True
        raise ValueError("EXPECTED_FAILURE_AFTER_SIGNAL_EFFECT")

    registry = PaperJobRegistry([PaperJobDefinition(job_run.job_key, write_then_fail)])
    completed_at = job_run.scheduled_for + timedelta(minutes=1)
    with pytest.raises(ValueError, match="EXPECTED_FAILURE_AFTER_SIGNAL_EFFECT"):
        run_paper_once(engine, job_run, registry, now=lambda: completed_at)

    with engine.connect() as connection:
        record = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record is not None
        assert record.status is JobRunStatus.FAILED
        assert record.failure_code == "ValueError"
        assert connection.execute(
            text("SELECT count(*) FROM paper_effects WHERE job_run_id=:run_id"),
            {"run_id": job_run.job_run_id},
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM signals WHERE instrument_id=:instrument_id"),
            {"instrument_id": instrument_id},
        ).scalar_one() == 0

    assert run_paper_once(
        engine, job_run, registry, now=lambda: completed_at + timedelta(minutes=1),
    ) is PaperCycleOutcome.SKIPPED_TERMINAL
    assert calls == [job_run.job_run_id]
    engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("terminal_failure", (False, True))
def test_terminal_one_shot_restart_does_not_rebind_unavailable_durable_inputs(
    terminal_failure: bool,
) -> None:
    """Completed jobs are idempotent even after their PIT input loader goes offline."""
    engine = _engine()
    job_run = create_scheduled_job_run(
        f"paper-one-shot-terminal-rebind-{uuid4()}",
        datetime(2026, 10, 14, 5, 20, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    bind_calls = []
    work_calls = []

    class VanishingDurableInputs:
        def bind(self, connection):
            bind_calls.append(job_run.job_run_id)
            if len(bind_calls) > 1:
                raise RuntimeError("PAPER_INPUTS_NO_LONGER_AVAILABLE")

            def work(runtime):
                work_calls.append(runtime.cycle.job_run.job_run_id)
                if terminal_failure:
                    raise ValueError("EXPECTED_FIRST_TERMINAL_FAILURE")

            return work

    registry = PaperJobRegistry(
        [PaperJobDefinition(job_run.job_key, VanishingDurableInputs())]
    )
    clock = job_run.scheduled_for + timedelta(minutes=1)
    if terminal_failure:
        with pytest.raises(ValueError, match="EXPECTED_FIRST_TERMINAL_FAILURE"):
            run_paper_once(engine, job_run, registry, now=lambda: clock)
    else:
        assert run_paper_once(engine, job_run, registry, now=lambda: clock) is PaperCycleOutcome.EXECUTED

    with engine.connect() as connection:
        record_before = SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id)
        assert record_before is not None
        assert record_before.status is (
            JobRunStatus.FAILED if terminal_failure else JobRunStatus.SUCCEEDED
        )

    assert run_paper_once(
        engine,
        job_run,
        registry,
        now=lambda: clock + timedelta(minutes=2),
    ) is PaperCycleOutcome.SKIPPED_TERMINAL
    assert bind_calls == [job_run.job_run_id]
    assert work_calls == [job_run.job_run_id]

    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id) == record_before
    engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("with_effect", (False, True))
def test_terminal_claim_race_authenticates_the_winners_effects(with_effect: bool) -> None:
    engine = _engine()
    run = create_scheduled_job_run(
        f"paper-one-shot-terminal-race-{uuid4()}",
        datetime(2026, 10, 14, 5, 25, tzinfo=UTC),
    )
    clock = run.scheduled_for + timedelta(minutes=1)
    instrument = uuid4()
    _prepare_job(engine, run)

    class BindingWithCompetingCompletion:
        def bind(self, connection):
            # The loser has already observed an absent run. A second real
            # PostgreSQL transaction commits before the loser tries its claim.
            with engine.begin() as competing:
                repository = SqlAlchemyJobRunRepository(competing)
                assert repository.claim(run)
                if with_effect:
                    competing.execute(text(
                        "INSERT INTO instruments(instrument_id, canonical_symbol, exchange, status) "
                        "VALUES (:id, :symbol, 'TEST', 'ACTIVE')"
                    ), {"id": instrument, "symbol": f"RACE-{instrument}"})
                    cycle = PaperCycleContext(run)
                    fields = dict(
                        instrument_id=instrument, strategy_version="race-v1",
                        decision_time=run.scheduled_for, signal_type=SignalType.ENTRY,
                        conviction=Decimal("0.75"), inputs_hash="e" * 64,
                    )
                    signal = Signal(signal_id=cycle.signal_id(**fields), **fields)
                    assert PaperSignalWriter(
                        SqlAlchemyPaperSignalRepository(competing)
                    ).record(cycle, signal)
                assert repository.complete(create_job_run_completion(
                    run, JobRunStatus.FAILED, clock, failure_code="ControlledRace",
                ))
            return lambda runtime: pytest.fail("The losing claim re-executed work")

    registry = PaperJobRegistry([PaperJobDefinition(run.job_key, BindingWithCompetingCompletion())])
    try:
        if with_effect:
            with pytest.raises(RuntimeError, match="PAPER_JOB_TERMINAL_EFFECT_CONFLICT"):
                run_paper_once(engine, run, registry, now=lambda: clock)
        else:
            assert run_paper_once(engine, run, registry, now=lambda: clock) is PaperCycleOutcome.SKIPPED_TERMINAL
        with engine.connect() as connection:
            stored = SqlAlchemyJobRunRepository(connection).get_record_for_run(run)
            assert stored is not None and stored.status is JobRunStatus.FAILED
            count = connection.execute(text(
                "SELECT count(*) FROM paper_effects WHERE job_run_id=:id"
            ), {"id": run.job_run_id}).scalar_one()
            assert count == int(with_effect)
    finally:
        engine.dispose()


@pytest.mark.integration
def test_incomplete_one_shot_restart_rejects_before_durable_input_rebind() -> None:
    """CLAIMED is never treated as terminal and never reruns PIT preparation."""
    engine = _engine()
    job_run = create_scheduled_job_run(
        f"paper-one-shot-incomplete-rebind-{uuid4()}",
        datetime(2026, 10, 14, 5, 25, tzinfo=UTC),
    )
    _prepare_job(engine, job_run)
    with engine.begin() as connection:
        assert SqlAlchemyJobRunRepository(connection).claim(job_run)

    bind_calls = []

    class UnexpectedRebind:
        def bind(self, connection):
            bind_calls.append(job_run.job_run_id)
            raise AssertionError("INCOMPLETE_RUN_MUST_NOT_REBIND")

    registry = PaperJobRegistry(
        [PaperJobDefinition(job_run.job_key, UnexpectedRebind())]
    )
    with pytest.raises(RuntimeError, match="PAPER_JOB_INCOMPLETE_PRIOR_CLAIM"):
        run_paper_once(
            engine,
            job_run,
            registry,
            now=lambda: job_run.scheduled_for + timedelta(minutes=1),
        )

    assert bind_calls == []
    with engine.connect() as connection:
        assert SqlAlchemyJobRunRepository(connection).get_record(job_run.job_run_id).status is JobRunStatus.CLAIMED
    engine.dispose()
