"""Read-only qualification of a database for canonical market LAB ingestion."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable

from sqlalchemy import Connection, text

from hope.application.market_data.lab_import import validate_lab_database_name
from hope.infrastructure.market_data.file_provider import (
    MarketDataFileEvidence,
    market_data_file_evidence_sha256,
)
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_sha256,
    validate_provider_rights_storage_authorization,
)
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_sha256,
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

# These explicitly named objects enforce ingestion-critical invariants that column
# introspection and an intact migration ledger cannot prove.  Keep the contract
# bounded to stable names declared by migrations rather than depending on
# PostgreSQL-generated names.
_CANONICAL_CONSTRAINTS: dict[str, frozenset[str]] = {
    "identity_mappings": frozenset(
        {
            "ck_identity_mapping_source_symbol_canonical",
            "ck_identity_mapping_broker_id_canonical",
            "ck_identity_mapping_reason_canonical",
            "ck_identity_mapping_active_binding",
            "ck_identity_mapping_terminal_binding",
            "ck_identity_mapping_nonactive_reason",
        }
    ),
    "dataset_versions": frozenset(
        {
            "ck_dataset_versions_version_canonical",
            "ck_dataset_versions_vintage_label_canonical",
        }
    ),
    "universe_versions": frozenset({"ck_universe_versions_version_canonical"}),
    "universe_members": frozenset({"ck_universe_members_valid_interval"}),
    "market_bars": frozenset(
        {
            "ck_market_bars_open_finite",
            "ck_market_bars_high_finite",
            "ck_market_bars_low_finite",
            "ck_market_bars_close_finite",
            "ck_market_bars_volume_finite",
        }
    ),
    "market_data_coverage_manifests": frozenset(
        {"ck_market_data_manifest_universe_required"}
    ),
}

_CANONICAL_TRIGGERS: dict[str, frozenset[str]] = {
    "datasets": frozenset({"trg_datasets_sealed_metadata"}),
    "dataset_versions": frozenset(
        {
            "trg_dataset_versions_sealed",
            "trg_market_data_version_finalization",
            "trg_market_data_manifest_unique_coverage",
            "trg_market_data_manifest_identity_continuity",
            "trg_market_data_manifest_identity_canonical",
            "trg_market_data_manifest_window_contract",
            "trg_market_data_manifest_structure",
        }
    ),
    "universes": frozenset({"trg_versioned_universe_metadata_immutable"}),
    "universe_versions": frozenset(
        {
            "trg_market_data_manifest_universe_version_immutable",
            "trg_referenced_universe_version_immutable",
        }
    ),
    "universe_members": frozenset(
        {
            "trg_universe_members_immutable",
            "trg_market_data_manifest_universe_member_immutable",
            "trg_referenced_universe_member_immutable",
        }
    ),
    "market_bars": frozenset({"trg_market_bars_immutable"}),
    "market_data_coverage_manifests": frozenset(
        {"trg_market_data_coverage_manifest_immutable"}
    ),
}

_EXPLORATORY_TABLES = frozenset({"source_batches", "daily_bars"})


def _evaluate_provider_permission(
    storage_authorization: MarketDataStorageAuthorization | None,
    provider_evidence: MarketDataFileEvidence | None,
    provider_rights_review: ProviderRightsReview | None,
    *,
    evaluated_at: datetime | None,
) -> tuple[bool, bool, str, str | None]:
    """Evaluate exact reviewed permission without reading provider payloads."""
    supplied = (
        storage_authorization is not None,
        provider_evidence is not None,
        provider_rights_review is not None,
        evaluated_at is not None,
    )
    if not any(supplied):
        return False, False, "NOT_EVALUATED", None
    if not all(supplied):
        raise ValueError("MARKET_LAB_PROVIDER_PERMISSION_EVIDENCE_INCOMPLETE")
    assert storage_authorization is not None
    assert provider_evidence is not None
    assert provider_rights_review is not None
    assert evaluated_at is not None
    try:
        validate_provider_rights_storage_authorization(
            provider_rights_review,
            storage_authorization,
        )
        storage_authorization.authorize(
            provider_evidence,
            evaluated_at=evaluated_at,
        )
    except (TypeError, ValueError) as error:
        return True, False, "DENIED", str(error)
    return True, True, "GRANTED", None


def _provider_permission_binding(
    storage_authorization: MarketDataStorageAuthorization | None,
    provider_evidence: MarketDataFileEvidence | None,
    provider_rights_review: ProviderRightsReview | None,
) -> dict[str, str] | None:
    """Bind a permission verdict to exact non-payload evidence identities."""
    supplied = (
        storage_authorization is not None,
        provider_evidence is not None,
        provider_rights_review is not None,
    )
    if not any(supplied):
        return None
    if not all(supplied):
        raise ValueError("MARKET_LAB_PROVIDER_PERMISSION_EVIDENCE_INCOMPLETE")
    assert storage_authorization is not None
    assert provider_evidence is not None
    assert provider_rights_review is not None
    return {
        "market": provider_rights_review.market,
        "provider_rights_review_sha256": provider_rights_review_sha256(
            provider_rights_review
        ),
        "storage_authorization_sha256": (
            market_data_storage_authorization_sha256(storage_authorization)
        ),
        "file_evidence_sha256": market_data_file_evidence_sha256(
            provider_evidence
        ),
    }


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


def _missing_named_objects(
    rows: Iterable[tuple[object, object]],
    required: dict[str, frozenset[str]],
) -> dict[str, list[str]]:
    present: dict[str, set[str]] = {table: set() for table in required}
    for table, object_name in rows:
        if type(table) is str and table in present and type(object_name) is str:
            present[table].add(object_name)
    return {
        table: sorted(names - present[table])
        for table, names in required.items()
        if names - present[table]
    }


def inspect_market_lab_compatibility(
    connection: Connection,
    *,
    expected_database_name: str,
    migrations_dir: str | Path,
    storage_authorization: MarketDataStorageAuthorization | None = None,
    provider_evidence: MarketDataFileEvidence | None = None,
    provider_rights_review: ProviderRightsReview | None = None,
) -> dict[str, object]:
    """Inspect canonical ingestion prerequisites without reading payload rows.

    Compatibility is intentionally exact and fail closed: the database identity,
    required columns, complete migration filenames and every migration checksum
    must match. Exploratory tables are reported but never treated as canonical.
    Schema compatibility is not ingestion readiness; current provider permission
    metadata and its exact market-specific rights review are independently
    required without reading provider payload bytes.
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
    constraint_rows = connection.execute(
        text(
            "SELECT relation.relname,constraint_object.conname "
            "FROM pg_catalog.pg_constraint AS constraint_object "
            "JOIN pg_catalog.pg_class AS relation "
            "ON relation.oid=constraint_object.conrelid "
            "JOIN pg_catalog.pg_namespace AS namespace "
            "ON namespace.oid=relation.relnamespace "
            "WHERE namespace.nspname='public' "
            "AND relation.relname = ANY(:table_names) "
            "ORDER BY relation.relname,constraint_object.conname"
        ),
        {"table_names": list(_CANONICAL_CONSTRAINTS)},
    ).all()
    trigger_rows = connection.execute(
        text(
            "SELECT event_object_table,trigger_name "
            "FROM information_schema.triggers "
            "WHERE trigger_schema='public' "
            "AND event_object_table = ANY(:table_names) "
            "ORDER BY event_object_table,trigger_name"
        ),
        {"table_names": list(_CANONICAL_TRIGGERS)},
    ).all()
    missing_constraints = _missing_named_objects(
        constraint_rows, _CANONICAL_CONSTRAINTS
    )
    missing_triggers = _missing_named_objects(trigger_rows, _CANONICAL_TRIGGERS)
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
        and not missing_constraints
        and not missing_triggers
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
        provider_rights_review,
        evaluated_at=(
            generated_at.astimezone(UTC)
            if (
                storage_authorization is not None
                or provider_evidence is not None
                or provider_rights_review is not None
            )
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
    if missing_constraints:
        reasons.append("CANONICAL_CONSTRAINTS_MISSING")
    if missing_triggers:
        reasons.append("CANONICAL_TRIGGERS_MISSING")
    if migration_state != "EXACT":
        reasons.append("CANONICAL_MIGRATION_HISTORY_NOT_EXACT")
    if observed_tables & _EXPLORATORY_TABLES:
        reasons.append("EXPLORATORY_TABLES_NOT_CANONICAL_INPUT")
    if not permission_evaluated:
        reasons.append("PROVIDER_PERMISSION_NOT_EVALUATED")
    elif not permission_granted:
        reasons.append("PROVIDER_PERMISSION_NOT_GRANTED")

    permission_binding = _provider_permission_binding(
        storage_authorization,
        provider_evidence,
        provider_rights_review,
    )

    return {
        "schema": "hope.market-lab-compatibility.v7",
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
        "missing_constraints": missing_constraints,
        "missing_triggers": missing_triggers,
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
        "provider_permission_binding": permission_binding,
        "provider_payload_read": False,
        "writes_performed": False,
        "paper_authority": False,
        "release_admission": False,
        "live_enabled": False,
    }
