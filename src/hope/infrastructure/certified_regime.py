"""Read-only adapter from sealed PostgreSQL data to regime research."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from hope.application.experiments.config_hash import configuration_hash
from hope.application.experiments.evaluation_protocol import ResearchEvaluationPlanDefinition
from hope.application.experiments.market_regime import (
    RegimeConfig,
    RegimeDecision,
    RegimePanel,
    classify_regime,
)
from hope.application.experiments.regime_family_evaluation import (
    RegimeConditionedEvaluation,
    bind_regime_conditioned_evaluation,
)
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.domain.strategy_family import ResearchMarket
from hope.infrastructure.market_data.storage_authorization import MarketDataStorageAuthorization
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    require_provider_rights_use,
)
from hope.infrastructure.repositories.market_contexts import PITMarketContextRepository
from hope.infrastructure.repositories.universe_snapshots import UniverseSnapshotRepository

MARKET_EXCHANGES = {
    ResearchMarket.INDIA: frozenset({"NSE", "BSE"}),
    ResearchMarket.USA: frozenset({"NYSE", "NASDAQ", "AMEX", "ARCA"}),
}


@dataclass(frozen=True, slots=True)
class RegimeResearchScope:
    market: ResearchMarket
    dataset_version_id: UUID
    universe_version_id: UUID
    benchmark_id: UUID
    calendar: MarketSessionCalendar
    calendar_known_at: datetime
    config: RegimeConfig

    @property
    def digest(self) -> str:
        known_at = self.calendar_known_at
        if known_at.tzinfo is None or known_at.utcoffset() is None:
            raise ValueError("REGIME_CALENDAR_KNOWLEDGE_TIME_REQUIRED")
        return configuration_hash({
            "schema": "hope.research.regime-scope.v1",
            "market": self.market.value,
            "dataset_version_id": str(self.dataset_version_id),
            "universe_version_id": str(self.universe_version_id),
            "benchmark_id": str(self.benchmark_id),
            "calendar": [[start.isoformat(), end.isoformat()] for start, end in self.calendar.sessions],
            "calendar_known_at": known_at.astimezone(UTC).isoformat(),
            "config_sha256": self.config.digest,
        })


def classify_certified_regime(
    connection: Connection,
    *,
    scope: RegimeResearchScope,
    expected_scope_sha256: str,
    as_of: datetime,
    storage_authorization: MarketDataStorageAuthorization | None = None,
    provider_rights_review: ProviderRightsReview | None = None,
) -> RegimeDecision:
    """Use a predeclared close-stamped daily panel and durable historical membership."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("REGIME_REQUIRES_AWARE_TIME")
    as_of = as_of.astimezone(UTC)

    def refuse(reason: str) -> RegimeDecision:
        return RegimeDecision(scope.market, as_of, scope.config.digest, None, None, reason, None)

    if (storage_authorization is None) != (provider_rights_review is None):
        return refuse("PROVIDER_RIGHTS_REQUIRED")
    if storage_authorization is not None and provider_rights_review is not None:
        evaluated_at: object = connection.execute(
            text("SELECT clock_timestamp()")
        ).scalar_one()
        if (
            type(evaluated_at) is not datetime
            or evaluated_at.tzinfo is None
            or evaluated_at.utcoffset() is None
        ):
            return refuse("PROVIDER_RIGHTS_REFUSED")
        try:
            require_provider_rights_use(
                provider_rights_review,
                storage_authorization,
                market=scope.market.value,
                rights=("DERIVED_ANALYTICS", "BACKTESTING"),
                evaluated_at=evaluated_at,
            )
        except (TypeError, ValueError):
            return refuse("PROVIDER_RIGHTS_REFUSED")

    scope_hash = scope.digest
    if scope_hash != expected_scope_sha256:
        return refuse("SCOPE_PREDECLARATION_MISMATCH")
    if scope.calendar_known_at.astimezone(UTC) > as_of:
        return refuse("CALENDAR_UNAVAILABLE_AT_DECISION")
    sessions = tuple(end for _, end in scope.calendar.sessions if end <= as_of)[-scope.config.required_sessions:]
    if len(sessions) != scope.config.required_sessions:
        return refuse("INSUFFICIENT_SESSIONS")
    if (as_of - sessions[-1]).total_seconds() > scope.config.max_age_seconds:
        return refuse("STALE_SESSION")

    universe = UniverseSnapshotRepository(connection).get(scope.universe_version_id)
    if universe is None or not universe.version.pit_certified:
        return refuse("CERTIFIED_UNIVERSE_UNAVAILABLE")
    active = universe.active_instrument_ids(sessions[0])
    if scope.benchmark_id not in active or len(active) < 2:
        return refuse("BENCHMARK_OR_BREADTH_UNAVAILABLE")
    if any(universe.active_instrument_ids(end) != active for end in (*sessions[1:], as_of)):
        return refuse("UNIVERSE_MEMBERSHIP_CHANGED")

    rows = connection.execute(
        text("SELECT instrument_id, exchange FROM instruments WHERE instrument_id = ANY(:instrument_ids)"),
        {"instrument_ids": list(active)},
    ).all()
    exchanges = {row.instrument_id: row.exchange for row in rows}
    if set(exchanges) != set(active) or any(exchange not in MARKET_EXCHANGES[scope.market] for exchange in exchanges.values()):
        return refuse("INSTRUMENT_MARKET_MISMATCH")

    contexts = PITMarketContextRepository(connection)
    try:
        manifest = contexts.manifest_hash(
            scope.dataset_version_id, universe_version_id=scope.universe_version_id,
            required_interval_seconds=86400,
        )
        pit = contexts.get(
            scope.dataset_version_id, as_of=as_of, universe_version_id=scope.universe_version_id,
            instrument_ids=active, storage_authorization=storage_authorization,
        )
    except ValueError:
        return refuse("CERTIFIED_DATA_REFUSED")
    except RuntimeError as error:
        if str(error) != "PIT_MARKET_CONTEXT_DATASET_VERSION_NOT_FOUND":
            raise
        return refuse("CERTIFIED_DATA_UNAVAILABLE")

    session_set = set(sessions)
    panel = RegimePanel(
        market=scope.market,
        benchmark=str(scope.benchmark_id),
        members=tuple(str(item) for item in active if item != scope.benchmark_id),
        completed_session_ends=sessions,
        manifest_sha256=manifest,
        bars=tuple(bar for bar in pit.bars if bar.event_time.astimezone(UTC) in session_set),
        scope_sha256=scope_hash,
    )
    return classify_regime(panel, as_of=as_of, config=scope.config)


def bind_certified_regime_evaluation(
    connection: Connection,
    *,
    scope: RegimeResearchScope,
    expected_scope_sha256: str,
    as_of: datetime,
    family: str,
    evaluation_plan: ResearchEvaluationPlanDefinition,
    storage_authorization: MarketDataStorageAuthorization | None = None,
    provider_rights_review: ProviderRightsReview | None = None,
) -> RegimeConditionedEvaluation:
    decision = classify_certified_regime(
        connection, scope=scope, expected_scope_sha256=expected_scope_sha256,
        as_of=as_of, storage_authorization=storage_authorization,
        provider_rights_review=provider_rights_review,
    )
    return bind_regime_conditioned_evaluation(
        decision, family=family, market=scope.market, at=as_of, evaluation_plan=evaluation_plan,
    )
