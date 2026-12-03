from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from hope.application.market_data.lab_compatibility import (
    inspect_market_lab_compatibility,
)
from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
)
from hope.infrastructure.postgres.migrations import apply_migrations


@pytest.mark.integration
def test_market_lab_probe_rejects_exploratory_schema_then_accepts_exact_chain(
    postgres_engine, request
):
    database_name = f"hope_market_lab_{uuid4().hex}"
    admin_engine = create_engine(postgres_engine.url, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{database_name}"')
    lab_engine = create_engine(postgres_engine.url.set(database=database_name))

    def cleanup() -> None:
        lab_engine.dispose(close=True)
        with admin_engine.connect() as admin:
            admin.exec_driver_sql(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)')
        admin_engine.dispose(close=True)

    request.addfinalizer(cleanup)
    migrations_dir = Path(__file__).parents[2] / "migrations"

    with lab_engine.begin() as connection:
        connection.execute(text("CREATE TABLE source_batches(id bigint PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE daily_bars(id bigint PRIMARY KEY)"))
        connection.execute(text(
            "CREATE TABLE hope_schema_migrations("
            "version text PRIMARY KEY,checksum char(64),applied_at timestamptz DEFAULT now())"
        ))
        connection.execute(text(
            "INSERT INTO hope_schema_migrations(version,checksum) "
            "VALUES ('001_initial.sql',repeat('0',64))"
        ))

    with lab_engine.connect() as connection:
        with connection.begin():
            report = inspect_market_lab_compatibility(
                connection,
                expected_database_name=database_name,
                migrations_dir=migrations_dir,
            )
        assert report["canonical_schema_compatible"] is False
        assert report["schema_ready"] is False
        assert report["ingestion_ready"] is False
        assert report["provider_payload_read"] is False
        assert report["writes_performed"] is False
        assert report["exploratory_tables_present"] == ["daily_bars", "source_batches"]
        assert report["migration_history"]["state"] == "INVALID"

    with lab_engine.begin() as connection:
        connection.execute(text("DROP TABLE hope_schema_migrations"))

    with lab_engine.begin() as connection:
        apply_migrations(connection, migrations_dir)

    with lab_engine.connect() as connection:
        with connection.begin():
            report = inspect_market_lab_compatibility(
                connection,
                expected_database_name=database_name,
                migrations_dir=migrations_dir,
            )
        assert report["canonical_schema_compatible"] is True
        assert report["schema_ready"] is True
        assert report["ingestion_ready"] is False
        assert report["migration_history"]["state"] == "EXACT"
        assert report["migration_history"]["applied_count"] == report[
            "migration_history"
        ]["expected_count"]
        assert report["provider_permission_evaluated"] is False
        assert report["provider_permission_state"] == "NOT_EVALUATED"
        assert "PROVIDER_PERMISSION_NOT_EVALUATED" in report["reasons"]
        assert report["paper_authority"] is False
        assert report["release_admission"] is False
        assert report["live_enabled"] is False

        evaluated_at = datetime.fromisoformat(report["generated_at"]).astimezone(UTC)
        source = "SYNTHETIC_PERMISSION_TEST"
        evidence = MarketDataFileEvidence(
            source=source,
            payload_sha256="a" * 64,
            provider_contract_sha256="b" * 64,
            observed_at=evaluated_at - timedelta(minutes=1),
        )
        authorization = MarketDataStorageAuthorization(
            source=source,
            provider_contract_sha256="b" * 64,
            decision_receipt_sha256="c" * 64,
            permission_state="GRANTED",
            usage_scope="RESEARCH_STORAGE",
            valid_from=evaluated_at - timedelta(days=1),
            valid_until=evaluated_at + timedelta(days=2),
            retain_until=evaluated_at + timedelta(days=1),
            display_permitted=False,
        )
        with connection.begin():
            authorized = inspect_market_lab_compatibility(
                connection,
                expected_database_name=database_name,
                migrations_dir=migrations_dir,
                storage_authorization=authorization,
                provider_evidence=evidence,
            )
        assert authorized["schema_ready"] is True
        assert authorized["provider_permission_evaluated"] is True
        assert authorized["provider_permission_state"] == "GRANTED"
        assert authorized["provider_permission_reason"] is None
        assert authorized["ingestion_ready"] is True
        assert authorized["provider_payload_read"] is False

        expired = MarketDataStorageAuthorization(
            source=source,
            provider_contract_sha256="b" * 64,
            decision_receipt_sha256="d" * 64,
            permission_state="GRANTED",
            usage_scope="RESEARCH_STORAGE",
            valid_from=evaluated_at - timedelta(days=2),
            valid_until=evaluated_at - timedelta(microseconds=1),
            retain_until=evaluated_at - timedelta(microseconds=1),
            display_permitted=False,
        )
        with connection.begin():
            expired_report = inspect_market_lab_compatibility(
                connection,
                expected_database_name=database_name,
                migrations_dir=migrations_dir,
                storage_authorization=expired,
                provider_evidence=evidence,
            )
        assert expired_report["schema_ready"] is True
        assert expired_report["provider_permission_state"] == "DENIED"
        assert expired_report["provider_permission_reason"] == (
            "MARKET_DATA_STORAGE_AUTHORIZATION_NOT_CURRENT"
        )
        assert expired_report["ingestion_ready"] is False

    with lab_engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE datasets ALTER COLUMN source TYPE varchar(32), "
                "ALTER COLUMN source DROP NOT NULL"
            )
        )

    with lab_engine.connect() as connection:
        with connection.begin():
            wrong_type = inspect_market_lab_compatibility(
                connection,
                expected_database_name=database_name,
                migrations_dir=migrations_dir,
            )
        assert wrong_type["migration_history"]["state"] == "EXACT"
        assert wrong_type["canonical_schema_compatible"] is False
        assert wrong_type["schema_ready"] is False
        assert wrong_type["ingestion_ready"] is False
        assert wrong_type["invalid_column_types"] == {
            "datasets": {
                "source": {"expected": "text", "actual": "varchar"},
            }
        }
        assert wrong_type["invalid_column_nullability"] == {
            "datasets": {
                "source": {"expected": "NO", "actual": "YES"},
            }
        }
        assert "CANONICAL_COLUMN_TYPES_INVALID" in wrong_type["reasons"]
        assert "CANONICAL_COLUMN_NULLABILITY_INVALID" in wrong_type["reasons"]

    with lab_engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE datasets ALTER COLUMN source TYPE text, "
                "ALTER COLUMN source SET NOT NULL"
            )
        )
        connection.execute(
            text(
                "ALTER TABLE market_bars "
                "DROP CONSTRAINT ck_market_bars_close_finite"
            )
        )
        connection.execute(
            text("DROP TRIGGER trg_market_bars_immutable ON market_bars")
        )

    with lab_engine.connect() as connection:
        with connection.begin():
            missing_integrity = inspect_market_lab_compatibility(
                connection,
                expected_database_name=database_name,
                migrations_dir=migrations_dir,
            )
        assert missing_integrity["migration_history"]["state"] == "EXACT"
        assert missing_integrity["invalid_column_types"] == {}
        assert missing_integrity["invalid_column_nullability"] == {}
        assert missing_integrity["canonical_schema_compatible"] is False
        assert missing_integrity["schema_ready"] is False
        assert missing_integrity["ingestion_ready"] is False
        assert missing_integrity["missing_constraints"] == {
            "market_bars": ["ck_market_bars_close_finite"]
        }
        assert missing_integrity["missing_triggers"] == {
            "market_bars": ["trg_market_bars_immutable"]
        }
        assert "CANONICAL_CONSTRAINTS_MISSING" in missing_integrity["reasons"]
        assert "CANONICAL_TRIGGERS_MISSING" in missing_integrity["reasons"]

    with lab_engine.connect() as connection:
        with connection.begin(), pytest.raises(
            ValueError, match="MARKET_DATA_LAB_DATABASE_IDENTITY_MISMATCH"
        ):
            inspect_market_lab_compatibility(
                connection,
                expected_database_name="hope_expected_lab",
                migrations_dir=migrations_dir,
            )


@pytest.mark.integration
def test_market_lab_probe_rejects_production_database_before_identity_mismatch(
    postgres_engine,
):
    migrations_dir = Path(__file__).parents[2] / "migrations"
    with postgres_engine.connect() as connection:
        with connection.begin(), pytest.raises(
            ValueError, match="MARKET_DATA_PRODUCTION_DATABASE_FORBIDDEN"
        ):
            inspect_market_lab_compatibility(
                connection,
                expected_database_name="hope_expected_lab",
                migrations_dir=migrations_dir,
            )
