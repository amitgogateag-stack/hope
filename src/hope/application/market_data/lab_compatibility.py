"""Read-only qualification of a database for canonical market LAB ingestion."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable

from sqlalchemy import Connection, text

from hope.application.market_data.lab_import import validate_lab_database_name
from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
)
from hope.infrastructure.postgres.migrations import migration_inventory, validate_history


_CANONICAL_COLUMNS: dict[str, frozenset[str]] = {
    "instruments": frozenset({"instrument_id", "canonical_symbol", "exchange", "status"}),
    "identity_mappings": frozenset(
        {"source_symbol", "canonical_instrument_id", "status"}
    ),
    "datasets": frozenset({"dataset_id", "name", "source", "pit_certified"}),
    "dataset_versions": frozenset(
        {
            "dataset_version_id",
            "dataset_id",
            "version",
            "vintage_label",
            "immutable",
        }
    ),
    "universes": frozenset({"universe_id", "name"}),
    "universe_versions": frozenset(
        {"universe_version_id", "universe_id", "version", "pit_certified"}
    ),
    "universe_members": frozenset(
        {"universe_version_id", "instrument_id", "valid_from", "valid_to"}
    ),
    "market_bars": frozenset(
        {
            "dataset_version_id",
            "instrument_id",
            "event_time",
            "available_time",
            "ingestion_time",
            "effective_time",
            "open",
            "high",
            "low",
            "close",
            "volume",
        }
    ),
    "market_data_coverage_manifests": frozenset(
        {
            "dataset_version_id",
            "universe_version_id",
            "manifest",
            "manifest_hash",
        }
    ),
}

_CANONICAL_COLUMN_TYPES: dict[str, dict[str, str]] = {
    "instruments": {
        "instrument_id": "uuid",
        "canonical_symbol": "text",
        "exchange": "text",
        "status": "text",
    },
    "identity_mappings": {
        "source_symbol": "text",
        "canonical_instrument_id": "uuid",
        "status": "text",
    },
    "datasets": {
        "dataset_id": "uuid",
        "name": "text",
        "source": "text",
        "pit_certified": "bool",
    },
    "dataset_versions": {
        "dataset_version_id": "uuid",
        "dataset_id": "uuid",
        "version": "text",
        "vintage_label": "text",
        "immutable": "bool",
    },
    "universes": {"universe_id": "uuid", "name": "text"},
    "universe_versions": {
        "universe_version_id": "uuid",
        "universe_id": "uuid",
        "version": "text",
        "pit_certified": "bool",
    },
    "universe_members": {
        "universe_version_id": "uuid",
        "instrument_id": "uuid",
        "valid_from": "timestamptz",
        "valid_to": "timestamptz",
    },
    "market_bars": {
        "dataset_version_id": "uuid",
        "instrument_id": "uuid",
        "event_time": "timestamptz",
        "available_time": "timestamptz",
        "ingestion_time": "timestamptz",
        "effective_time": "timestamptz",
        "open": "numeric",
        "high": "numeric",
        "low": "numeric",
        "close": "numeric",
        "volume": "numeric",
    },
    "market_data_coverage_manifests": {
        "dataset_version_id": "uuid",
        "universe_version_id": "uuid",
        "manifest": "jsonb",
        "manifest_hash": "bpchar",
    },
}

_CANONICAL_NULLABLE_COLUMNS = frozenset(
    {
        ("identity_mappings", "canonical_instrument_id"),
        ("universe_members", "valid_from"),
        ("universe_members", "valid_to"),
        ("market_bars", "effective_time"),
        ("market_data_coverage_manifests", "universe_version_id"),
    }
)

_EXPLORATORY_TABLES = frozenset({"source_batches", "daily_bars"})


def _evaluate_provider_permission(
    storage_authorization: MarketDataStorageAuthorization | None,
    provider_evidence: MarketDataFileEvidence | None,
    *,
    evaluated_at: datetime | None,
) -> tuple[bool, bool, str, str | None]:
    """Evaluate permission metadata without opening or reading provider payloads."""
    supplied = (
        storage_authorization is not None,
        provider_evidence is not None,
        evaluated_at is not None,
    )
    if not any(supplied):
        return False, False, "NOT_EVALUATED", None
    if not all(supplied):
        raise ValueError("MARKET_LAB_PROVIDER_PERMISSION_EVIDENCE_INCOMPLETE")
    assert storage_authorization is not None
    assert provider_evidence is not None
    assert evaluated_at is not None
    try:
        storage_authorization.authorize(
            provider_evidence,
            evaluated_at=evaluated_at,
        )
    except (TypeError, ValueError) as error:
        return True, False, "DENIED", str(error)
    return True, True, "GRANTED", None


def _missing_columns(rows: Iterable[tuple[object, object]]) -> dict[str, list[str]]:
    present: dict[str, set[str]] = {table: set() for table in _CANONICAL_COLUMNS}
    for table, column in rows:
        if type(table) is str and table in present and type(column) is str:
            present[table].add(column)
    return {
        table: sorted(required - present[table])
        for table, required in _CANONICAL_COLUMNS.items()
        if required - present[table]
    }


def _invalid_column_types(
    rows: Iterable[tuple[object, object, object]],
) -> dict[str, dict[str, dict[str, str]]]:
    invalid: dict[str, dict[str, dict[str, str]]] = {}
    for table, column, actual_type in rows:
        if (
            type(table) is not str
            or type(column) is not str
            or table not in _CANONICAL_COLUMN_TYPES
            or column not in _CANONICAL_COLUMN_TYPES[table]
        ):
            continue
        expected_type = _CANONICAL_COLUMN_TYPES[table][column]
        if actual_type != expected_type:
            invalid.setdefault(table, {})[column] = {
                "expected": expected_type,
                "actual": actual_type if type(actual_type) is str else "INVALID",
            }
    return invalid


def _invalid_column_nullability(
    rows: Iterable[tuple[object, object, object]],
) -> dict[str, dict[str, dict[str, str]]]:
    invalid: dict[str, dict[str, dict[str, str]]] = {}
    for table, column, actual_nullable in rows:
        if (
            type(table) is not str
            or type(column) is not str
            or table not in _CANONICAL_COLUMNS
            or column not in _CANONICAL_COLUMNS[table]
        ):
            continue
        expected_nullable = (
            "YES" if (table, column) in _CANONICAL_NULLABLE_COLUMNS else "NO"
        )
        if actual_nullable != expected_nullable:
            invalid.setdefault(table, {})[column] = {
                "expected": expected_nullable,
                "actual": (
                    actual_nullable
                    if type(actual_nullable) is str
                    else "INVALID"
                ),
            }
    return invalid


def inspect_market_lab_compatibility(
    connection: Connection,
    *,
    expected_database_name: str,
    migrations_dir: str | Path,
    storage_authorization: MarketDataStorageAuthorization | None = None,
    provider_evidence: MarketDataFileEvidence | None = None,
) -> dict[str, object]:
    """Inspect canonical ingestion prerequisites without reading payload rows.

    Compatibility is intentionally exact and fail closed: the database identity,
    required columns, complete migration filenames and every migration checksum
    must match. Exploratory tables are reported but never treated as canonical.
    Schema compatibility is not ingestion readiness; current provider permission
    metadata is independently required without reading provider payload bytes.
    Permission is evaluated at the PostgreSQL time observed by this read-only
    transaction; callers cannot inject an older authorization instant.
    """
    if not isinstance(connection, Connection):
        raise TypeError("MARKET_LAB_COMPATIBILITY_CONNECTION_REQUIRED")
    expected_database_name = validate_lab_database_name(expected_database_name)
    inventory = migration_inventory(migrations_dir)

    connection.execute(
        text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    )
    identity = connection.execute(
        text(
            "SELECT current_database(), CURRENT_TIMESTAMP, current_user, "
            "current_setting('server_version_num')"
        )
    ).one()
    actual_database_name, generated_at, database_principal, server_version = identity
    if actual_database_name == "hope":
        raise ValueError("MARKET_DATA_PRODUCTION_DATABASE_FORBIDDEN")
    if actual_database_name != expected_database_name:
        raise ValueError("MARKET_DATA_LAB_DATABASE_IDENTITY_MISMATCH")
    if type(generated_at) is not datetime or generated_at.tzinfo is None:
        raise ValueError("MARKET_LAB_COMPATIBILITY_DATABASE_TIME_INVALID")
    if type(database_principal) is not str or not database_principal:
        raise ValueError("MARKET_LAB_COMPATIBILITY_PRINCIPAL_INVALID")
    if type(server_version) is not str or not server_version.isdecimal():
        raise ValueError("MARKET_LAB_COMPATIBILITY_SERVER_VERSION_INVALID")

    names = tuple(_CANONICAL_COLUMNS) + tuple(sorted(_EXPLORATORY_TABLES))
    column_rows = connection.execute(
        text(
            "SELECT table_name, column_name, udt_name, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name = ANY(:table_names) "
            "ORDER BY table_name,column_name"
        ),
        {"table_names": list(names)},
    ).all()
    missing = _missing_columns(
        (table, column) for table, column, _, _ in column_rows
    )
    invalid_types = _invalid_column_types(
        (table, column, udt_name)
        for table, column, udt_name, _ in column_rows
    )
    invalid_nullability = _invalid_column_nullability(
        (table, column, nullable)
        for table, column, _, nullable in column_rows
    )
    observed_tables = {
        table for table, _, _, _ in column_rows if type(table) is str
    }

    migration_state = "ABSENT"
    migration_error: str | None = None
    applied_count = 0
    history_exists: object = connection.execute(
        text("SELECT pg_catalog.to_regclass('public.hope_schema_migrations')")
    ).scalar_one()
    if history_exists is not None:
        try:
            history_rows = [
                tuple(row)
                for row in connection.execute(
                    text(
                        "SELECT version,checksum FROM public.hope_schema_migrations "
                        "ORDER BY version LIMIT 1000"
                    )
                )
            ]
            applied_count = validate_history(inventory, history_rows)
            migration_state = (
                "EXACT" if applied_count == len(inventory) else "INCOMPLETE"
            )
        except Exception as error:
            migration_state = "INVALID"
            migration_error = str(error)

    compatible = (
        not missing
        and not invalid_types
        and not invalid_nullability
        and migration_state == "EXACT"
    )
    (
        permission_evaluated,
        permission_granted,
        permission_state,
        permission_reason,
    ) = _evaluate_provider_permission(
        storage_authorization,
        provider_evidence,
        evaluated_at=(
            generated_at.astimezone(UTC)
            if storage_authorization is not None or provider_evidence is not None
            else None
        ),
    )
    ingestion_ready = compatible and permission_granted
    reasons: list[str] = []
    if missing:
        reasons.append("CANONICAL_COLUMNS_MISSING")
    if invalid_types:
        reasons.append("CANONICAL_COLUMN_TYPES_INVALID")
    if invalid_nullability:
        reasons.append("CANONICAL_COLUMN_NULLABILITY_INVALID")
    if migration_state != "EXACT":
        reasons.append("CANONICAL_MIGRATION_HISTORY_NOT_EXACT")
    if observed_tables & _EXPLORATORY_TABLES:
        reasons.append("EXPLORATORY_TABLES_NOT_CANONICAL_INPUT")
    if not permission_evaluated:
        reasons.append("PROVIDER_PERMISSION_NOT_EVALUATED")
    elif not permission_granted:
        reasons.append("PROVIDER_PERMISSION_NOT_GRANTED")

    return {
        "schema": "hope.market-lab-compatibility.v4",
        "generated_at": generated_at.astimezone(UTC).isoformat(),
        "database_name": actual_database_name,
        "database_principal": database_principal,
        "postgresql_major": int(server_version) // 10000,
        "canonical_schema_compatible": compatible,
        "schema_ready": compatible,
        "ingestion_ready": ingestion_ready,
        "missing_columns": missing,
        "invalid_column_types": invalid_types,
        "invalid_column_nullability": invalid_nullability,
        "migration_history": {
            "state": migration_state,
            "applied_count": applied_count,
            "expected_count": len(inventory),
            "error": migration_error,
        },
        "exploratory_tables_present": sorted(observed_tables & _EXPLORATORY_TABLES),
        "reasons": reasons,
        "provider_permission_evaluated": permission_evaluated,
        "provider_permission_state": permission_state,
        "provider_permission_reason": permission_reason,
        "provider_payload_read": False,
        "writes_performed": False,
        "paper_authority": False,
        "release_admission": False,
        "live_enabled": False,
    }
