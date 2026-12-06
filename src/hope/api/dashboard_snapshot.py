"""Read-only, aggregate-only snapshot for a private HOPE dashboard.

This module does not start PAPER jobs, reconcile effects, or expose broker actions.
The export is local: operators decide where the resulting JSON is served.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import DBAPIError

from hope.api.dashboard_m2_snapshot import readers as m2_readers
from hope.api.dashboard_regimes import synthetic_regime_projection, verified_synthetic_regimes
from hope.application.experiments.market_regime import RegimeDecision
from hope.api.dashboard_projection import (
    EXPERIMENT_STATES,
    MARKET_DATA_UNAVAILABLE_REASONS,
    VERDICTS,
    verified_projections,
)
from hope.infrastructure.durable_file import durable_replace
from hope.infrastructure.repositories.market_data_manifest import (
    manifest_evidence,
    manifest_file_evidence,
    manifest_provider_rights_review,
    manifest_storage_authorization,
)
from hope.infrastructure.market_data.provider_rights import (
    validate_provider_rights_storage_authorization,
)


def _count(connection: Connection, query: str) -> int:
    result = connection.execute(text(query)).scalar_one()
    if type(result) is not int or result < 0:
        raise ValueError("HOPE_DASHBOARD_INVALID_COUNT")
    return result


def _validate_read_budget(statement_timeout_ms: int, lock_timeout_ms: int) -> None:
    if (
        type(statement_timeout_ms) is not int
        or not 1 <= statement_timeout_ms <= 120000
        or type(lock_timeout_ms) is not int
        or not 1 <= lock_timeout_ms <= statement_timeout_ms
    ):
        raise ValueError("HOPE_DASHBOARD_READ_TIMEOUT_INVALID")


def _market_data_projection(connection: Connection, generated: datetime) -> dict:
    """Expose only sealed market data whose provider display right is current."""
    def unavailable(reason: str) -> dict[str, str]:
        if reason not in MARKET_DATA_UNAVAILABLE_REASONS:
            raise ValueError("HOPE_DASHBOARD_MARKET_DATA_REASON_INVALID")
        return {"status": "UNAVAILABLE", "reason": reason}

    datasets = (
        connection.execute(
            text(
                "SELECT DISTINCT b.dataset_version_id, dv.immutable, dv.vintage_label, m.manifest "
                "FROM market_bars b "
                "LEFT JOIN dataset_versions dv ON dv.dataset_version_id=b.dataset_version_id "
                "LEFT JOIN market_data_coverage_manifests m "
                "ON m.dataset_version_id=b.dataset_version_id"
            )
        )
        .mappings()
        .all()
    )
    observed_at = generated.astimezone(UTC)
    retention_deadline: datetime | None = None
    for dataset in datasets:
        manifest = dataset["manifest"]
        if dataset["immutable"] is not True or dataset["vintage_label"] != "sealed":
            return unavailable("DATASET_NOT_SEALED")
        if type(manifest) is not dict:
            return unavailable("MANIFEST_INVALID")
        try:
            manifest_evidence(manifest)
        except (TypeError, ValueError):
            return unavailable("MANIFEST_INVALID")
        try:
            authorization = manifest_storage_authorization(manifest)
            rights_review = manifest_provider_rights_review(manifest)
            evidence = manifest_file_evidence(manifest)
        except (TypeError, ValueError):
            return unavailable("PROVIDER_AUTHORIZATION_INVALID")
        has_provider_evidence = "provider_evidence" in manifest
        if has_provider_evidence and authorization is None:
            return unavailable("PROVIDER_AUTHORIZATION_REQUIRED")
        if has_provider_evidence and rights_review is None:
            return unavailable("PROVIDER_AUTHORIZATION_REQUIRED")
        if not has_provider_evidence and (
            authorization is not None or rights_review is not None
        ):
            return unavailable("PROVIDER_AUTHORIZATION_INVALID")
        if authorization is not None:
            if evidence is None or rights_review is None:
                return unavailable("MANIFEST_INVALID")
            try:
                validate_provider_rights_storage_authorization(
                    rights_review,
                    authorization,
                )
            except (TypeError, ValueError):
                return unavailable("PROVIDER_AUTHORIZATION_INVALID")
            if authorization.permission_state != "GRANTED":
                return unavailable("PROVIDER_PERMISSION_NOT_GRANTED")
            if (
                authorization.display_permitted is not True
                or rights_review.state("PRIVATE_DASHBOARD_DISPLAY") != "GRANTED"
            ):
                return unavailable("PROVIDER_DISPLAY_NOT_PERMITTED")
            if observed_at >= authorization.retain_until:
                return unavailable("PROVIDER_RETENTION_EXPIRED")
            if not authorization.valid_from <= observed_at < authorization.valid_until:
                return unavailable("PROVIDER_AUTHORIZATION_NOT_CURRENT")
            try:
                authorization.authorize(evidence, evaluated_at=observed_at)
                rights_review.require(
                    "PRIVATE_DASHBOARD_DISPLAY",
                    evaluated_at=observed_at,
                )
            except (TypeError, ValueError):
                return unavailable("PROVIDER_AUTHORIZATION_INVALID")
            if retention_deadline is None or authorization.retain_until < retention_deadline:
                retention_deadline = authorization.retain_until

    total, event, available = connection.execute(
        text("SELECT count(*), max(event_time), max(available_time) FROM market_bars")
    ).one()
    if retention_deadline is not None:
        # CURRENT_TIMESTAMP stays fixed during the snapshot transaction.
        # Recheck the real database clock before exposing licensed metadata.
        checked_at = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        if not isinstance(checked_at, datetime) or checked_at.utcoffset() is None or checked_at < observed_at:
            return unavailable("PROVIDER_AUTHORIZATION_INVALID")
        if checked_at >= retention_deadline:
            return unavailable("PROVIDER_RETENTION_EXPIRED")
    if any(
        value is not None
        and isinstance(value, datetime)
        and value.tzinfo is not None
        and value > generated
        for value in (event, available)
    ):
        return unavailable("FUTURE_MARKET_TIMESTAMP")
    projection = {
        "bar_count": total,
        "latest_event_at": event.isoformat() if event else None,
        "latest_available_at": available.isoformat() if available else None,
        "freshness_policy": "UNKNOWN",
    }
    if retention_deadline is not None:
        projection["display_valid_until"] = retention_deadline.isoformat()
    return projection


def _optional_projections(connection: Connection, generated: datetime) -> dict:
    def scalar(query):
        return connection.execute(text(query)).scalar_one()

    def grouped(table, column, fields):
        # Field vocabularies are constants; unknown experiment labels collapse
        # into OTHER rather than exposing arbitrary text stored in the database.
        expression = column
        if table == "experiments":
            allowed = ",".join(f"'{key}'" for key in fields if key != "OTHER")
            expression = f"CASE WHEN status IN ({allowed}) THEN status ELSE 'OTHER' END"
        rows = dict(
            connection.execute(
                text(f"SELECT {expression}, count(*) FROM {table} GROUP BY 1")
            ).all()
        )
        if any(key not in fields for key in rows):
            raise ValueError("HOPE_DASHBOARD_PROJECTION_UNKNOWN_VERDICT")
        return {key: rows.get(key, 0) for key in fields}

    def research_experiments():
        counts = grouped("experiments", "status", EXPERIMENT_STATES)
        return {"total": sum(counts.values()), "by_status": counts}

    def decisions():
        counts = grouped("research_decisions", "decision", VERDICTS)
        return {"total": sum(counts.values()), "by_verdict": counts}

    def paper_activity():
        last = scalar(
            "SELECT max(completed_at) FROM job_runs WHERE left(job_key,6)='paper:' AND status='SUCCEEDED'"
        )
        no_trade = scalar(
            "SELECT count(*) FROM paper_no_trade_decisions n JOIN job_runs j ON j.job_run_id=n.job_run_id "
            "WHERE left(j.job_key,6)='paper:' AND j.status='SUCCEEDED'"
        )
        return {
            "last_completed_at": last.isoformat() if last is not None else None,
            "succeeded_no_trade": no_trade,
        }

    readers = {
        "datasets": lambda: {
            "registered": scalar("SELECT count(*) FROM datasets"),
            "pit_certified": scalar(
                "SELECT count(*) FROM datasets WHERE pit_certified IS TRUE"
            ),
        },
        "strategies": lambda: {
            "versions": scalar("SELECT count(*) FROM strategy_versions")
        },
        "experiments": research_experiments,
        "decisions": decisions,
        "paper_activity": paper_activity,
    }
    readers.update(m2_readers(connection, generated))
    readers["market_data"] = lambda: _market_data_projection(connection, generated)
    result = {"portfolio": {"status": "UNAVAILABLE"}}
    for name, reader in readers.items():
        try:
            with connection.begin_nested():
                result[name] = {"status": "AVAILABLE", **reader()}
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) not in {"42501", "42P01", "42703"}:
                raise
            # Optional schema/privilege gaps never manufacture zero activity and
            # never poison the read-only transaction's other verified sections.
            result[name] = {"status": "UNAVAILABLE"}
    return verified_projections(result, generated)


def build_dashboard_snapshot(
    connection: Connection,
    *,
    statement_timeout_ms: int = 15000,
    lock_timeout_ms: int = 3000,
    deployed_commit: str | None = None,
    data_classification: str | None = None,
    expected_database: str | None = None,
    synthetic_regimes: tuple[RegimeDecision, ...] = (),
) -> dict[str, object]:
    """Read a transactionally consistent snapshot; fail closed on missing state."""
    # The first SQL statement establishes a read-only repeatable-read snapshot.
    # No lock, broker credential or mutation is required by the dashboard.
    _validate_read_budget(statement_timeout_ms, lock_timeout_ms)
    if deployed_commit is not None and (
        not isinstance(deployed_commit, str)
        or not re.fullmatch(r"[0-9a-f]{40}", deployed_commit)
    ):
        raise ValueError("HOPE_DASHBOARD_DEPLOYED_COMMIT_INVALID")
    if (data_classification is None) != (expected_database is None):
        raise ValueError("HOPE_DASHBOARD_PROVENANCE_INCOMPLETE")
    if data_classification not in {None, "DISPOSABLE_LAB", "PRODUCTION_READ_ONLY"}:
        raise ValueError("HOPE_DASHBOARD_DATA_CLASSIFICATION_INVALID")
    if synthetic_regimes and data_classification != "DISPOSABLE_LAB":
        raise ValueError("HOPE_DASHBOARD_REGIME_SYNTHETIC_PROVENANCE_REQUIRED")
    if expected_database is not None and (
        not isinstance(expected_database, str)
        or not re.fullmatch(r"[A-Za-z0-9_]{1,63}", expected_database)
    ):
        raise ValueError("HOPE_DASHBOARD_EXPECTED_DATABASE_INVALID")
    connection.execute(
        text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    )
    # Transaction-local limits protect the exporter from DDL locks and expensive
    # reads without modifying the authenticated role or leaking settings into a
    # pooled connection. Values are validated integers, never SQL input strings.
    connection.execute(text(f"SET LOCAL statement_timeout = {statement_timeout_ms}"))
    connection.execute(text(f"SET LOCAL lock_timeout = {lock_timeout_ms}"))
    timestamp = connection.execute(text("SELECT CURRENT_TIMESTAMP")).scalar_one()
    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
        raise ValueError("HOPE_DASHBOARD_DATABASE_TIME_INVALID")
    provenance = None
    if expected_database is not None:
        actual_database = connection.execute(
            text("SELECT current_database()")
        ).scalar_one()
        if actual_database != expected_database:
            raise RuntimeError("HOPE_DASHBOARD_DATABASE_IDENTITY_MISMATCH")
        provenance = {
            "data_classification": data_classification,
            "database_identity_sha256": sha256(
                actual_database.encode("utf-8")
            ).hexdigest(),
            "synthetic_activity": data_classification == "DISPOSABLE_LAB",
            "execution_authorized": False,
            "live_enabled": False,
        }
    state = connection.execute(
        text(
            "SELECT state FROM paper_environment_control_events "
            "ORDER BY control_sequence DESC LIMIT 1"
        )
    ).scalar_one_or_none()
    if state not in {"RUNNING", "HALTED"}:
        raise RuntimeError("HOPE_DASHBOARD_PAPER_STATE_UNVERIFIED")
    research_runs = _count(connection, "SELECT count(*) FROM research_runs")
    jobs: dict[str, int] = {
        status: count for status, count in connection.execute(
            text(
                "SELECT status, count(*) AS n FROM job_runs "
                "WHERE left(job_key, 6) = 'paper:' GROUP BY status"
            )
        ).all()
    }
    if any(k not in {"CLAIMED", "SUCCEEDED", "FAILED"} for k in jobs):
        raise RuntimeError("HOPE_DASHBOARD_UNKNOWN_JOB_STATUS")
    if any(type(v) is not int or v < 0 for v in jobs.values()):
        raise ValueError("HOPE_DASHBOARD_INVALID_COUNT")
    # EXISTS avoids multiplying claims by ledger cardinality. These counts are
    # observations only: effects do not prove that a run is safe to reconcile.
    claims_with_effects = _count(
        connection,
        "SELECT count(*) FROM job_runs j WHERE left(j.job_key, 6) = 'paper:' "
        "AND j.status = 'CLAIMED' AND EXISTS "
        "(SELECT 1 FROM paper_effects e WHERE e.job_run_id = j.job_run_id)",
    )
    stale_claims = _count(
        connection,
        "SELECT count(*) FROM job_runs WHERE left(job_key, 6) = 'paper:' "
        "AND status = 'CLAIMED' AND created_at < CURRENT_TIMESTAMP - INTERVAL '1 hour'",
    )
    receipts = _count(
        connection,
        "SELECT count(*) FROM audit_events a JOIN job_runs j "
        "ON a.entity_id = CAST(j.job_run_id AS text) "
        "WHERE a.event_type = 'PAPER_RUN_RECONCILED' AND a.entity_type = 'JOB_RUN' "
        "AND left(j.job_key, 6) = 'paper:' AND j.status = 'SUCCEEDED'",
    )
    claimed = jobs.get("CLAIMED", 0)
    if (
        claims_with_effects > claimed
        or stale_claims > claimed
        or receipts > jobs.get("SUCCEEDED", 0)
    ):
        raise ValueError("HOPE_DASHBOARD_RECOVERY_COUNTS_INCONSISTENT")
    snapshot: dict[str, object] = {
        "schema_version": 2 if provenance is not None else 1,
        "source": "hope_postgresql",
        "deployed_commit": deployed_commit,
        "generated_at": timestamp.astimezone(UTC).isoformat(),
        "research": {"run_count": research_runs},
        "projections": _optional_projections(connection, timestamp),
        "paper": {
            "environment_state": state,
            "recovery": {
                "claimed_with_effects": claims_with_effects,
                "claimed_without_effects": claimed - claims_with_effects,
                "claims_older_than_one_hour": stale_claims,
                "reconciliation_receipts": receipts,
            },
            "job_runs": {
                "total": sum(jobs.values()),
                "claimed": jobs.get("CLAIMED", 0),
                "succeeded": jobs.get("SUCCEEDED", 0),
                "failed": jobs.get("FAILED", 0),
            },
        },
    }
    if provenance is not None:
        snapshot["provenance"] = provenance
    if synthetic_regimes:
        snapshot["regime_research"] = verified_synthetic_regimes(
            synthetic_regime_projection(synthetic_regimes), generated=timestamp, observed_at=timestamp,
        )
    return snapshot


def export_dashboard_snapshot(
    output: Path,
    database_url: str,
    *,
    connect_timeout_seconds: int = 10,
    statement_timeout_ms: int = 15000,
    lock_timeout_ms: int = 3000,
    deployed_commit: str | None = None,
    data_classification: str | None = None,
    expected_database: str | None = None,
) -> Path:
    """Atomically publish only a complete snapshot; never publish partial reads."""
    if not database_url:
        raise ValueError("HOPE_DATABASE_URL_REQUIRED")
    _validate_read_budget(statement_timeout_ms, lock_timeout_ms)
    if (
        type(connect_timeout_seconds) is not int
        or not 1 <= connect_timeout_seconds <= 60
    ):
        raise ValueError("HOPE_DASHBOARD_CONNECT_TIMEOUT_INVALID")
    engine = create_engine(
        database_url, connect_args={"connect_timeout": connect_timeout_seconds}
    )
    try:
        with engine.connect() as connection:
            snapshot = build_dashboard_snapshot(
                connection,
                statement_timeout_ms=statement_timeout_ms,
                lock_timeout_ms=lock_timeout_ms,
                deployed_commit=deployed_commit,
                data_classification=data_classification,
                expected_database=expected_database,
            )
            connection.rollback()
    finally:
        engine.dispose()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=".hope-dashboard-", suffix=".json", dir=output.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(snapshot, stream, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        durable_replace(temp_name, output)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return output


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Export local read-only HOPE dashboard metrics"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--deployed-commit")
    parser.add_argument(
        "--data-classification", choices=("DISPOSABLE_LAB", "PRODUCTION_READ_ONLY")
    )
    parser.add_argument("--expected-database")
    args = parser.parse_args()
    export_dashboard_snapshot(
        args.output,
        os.environ.get("HOPE_DATABASE_URL", ""),
        deployed_commit=args.deployed_commit,
        data_classification=args.data_classification,
        expected_database=args.expected_database,
    )
