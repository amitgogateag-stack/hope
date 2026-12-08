from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from hope.api.market_data_export_qualification import qualify_provider_export
from hope.application.market_data import lab_import as lab_import_module
from hope.application.market_data.export_qualification_receipt import (
    market_data_export_qualification_sha256,
)
from hope.application.market_data.lab_import import (
    ingest_verified_export_to_lab,
    validate_lab_import_receipt,
)
from hope.application.market_data.retention_inventory import inspect_provider_retention
from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_sha256,
)
from hope.infrastructure.postgres.migrations import apply_migrations


@pytest.mark.integration
def test_lab_export_import_is_atomic_manifest_bound_and_sealed(
    postgres_engine, tmp_path, request, monkeypatch
):
    lab_database_name = f"hope_lab_import_{uuid4().hex}"
    admin_engine = create_engine(postgres_engine.url, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{lab_database_name}"')
    lab_engine = create_engine(postgres_engine.url.set(database=lab_database_name))

    def cleanup() -> None:
        lab_engine.dispose(close=True)
        with admin_engine.connect() as admin:
            admin.exec_driver_sql(f'DROP DATABASE IF EXISTS "{lab_database_name}" WITH (FORCE)')
        admin_engine.dispose(close=True)

    request.addfinalizer(cleanup)
    postgres_engine = lab_engine
    migrations_dir = Path(__file__).parents[2] / "migrations"
    with postgres_engine.begin() as connection:
        apply_migrations(connection, migrations_dir)

    with postgres_engine.connect() as connection:
        transaction = connection.begin()
        try:
            database_name, database_oid = connection.execute(
                text(
                    "SELECT pg_catalog.current_database(), d.oid "
                    "FROM pg_catalog.pg_database AS d "
                    "WHERE d.datname = pg_catalog.current_database()"
                )
            ).one()
            assert database_name == lab_database_name
            assert type(database_oid) is int and database_oid > 0
            instrument_id = uuid4()
            dataset_id = uuid4()
            good_version_id = uuid4()
            failed_version_id = uuid4()
            source_failed_version_id = uuid4()
            expired_version_id = uuid4()
            qualification_failed_version_id = uuid4()
            market_failed_version_id = uuid4()
            universe_id = uuid4()
            universe_version_id = uuid4()
            t0 = datetime(2026, 11, 20, 14, 30, tzinfo=UTC)
            t1 = t0 + timedelta(minutes=1)
            t2 = t1 + timedelta(minutes=1)
            trusted_now = connection.execute(
                text("SELECT clock_timestamp()")
            ).scalar_one().astimezone(UTC)
            connection.execute(text(
                "INSERT INTO instruments(instrument_id,canonical_symbol,exchange,status) "
                "VALUES (:id,:symbol,'NASDAQ','ACTIVE')"
            ), {"id": instrument_id, "symbol": f"LAB-{instrument_id}"})
            connection.execute(text(
                "INSERT INTO datasets(dataset_id,name,source,pit_certified) "
                "VALUES (:id,:name,'TEST_EXPORT',TRUE)"
            ), {"id": dataset_id, "name": f"lab-import-{dataset_id}"})
            connection.execute(text(
                "INSERT INTO dataset_versions(dataset_version_id,dataset_id,version,vintage_label,immutable) "
                "VALUES (:good,:dataset,'good','staging',FALSE),"
                "(:failed,:dataset,'failed','staging',FALSE),"
                "(:source_failed,:dataset,'source-failed','staging',FALSE),"
                "(:expired,:dataset,'expired','staging',FALSE),"
                "(:qualification_failed,:dataset,'qualification-failed','staging',FALSE),"
                "(:market_failed,:dataset,'market-failed','staging',FALSE)"
            ), {
                "good": good_version_id,
                "failed": failed_version_id,
                "source_failed": source_failed_version_id,
                "expired": expired_version_id,
                "qualification_failed": qualification_failed_version_id,
                "market_failed": market_failed_version_id,
                "dataset": dataset_id,
            })
            connection.execute(text(
                "INSERT INTO universes(universe_id,name) VALUES (:id,:name)"
            ), {"id": universe_id, "name": f"lab-import-{universe_id}"})
            connection.execute(text(
                "INSERT INTO universe_versions(universe_version_id,universe_id,version,pit_certified,declared_member_count) "
                "VALUES (:id,:universe,'v1',TRUE,1)"
            ), {"id": universe_version_id, "universe": universe_id})
            connection.execute(text(
                "INSERT INTO universe_members(universe_version_id,instrument_id,valid_from,valid_to) "
                "VALUES (:universe,:instrument,:start,:end)"
            ), {"universe": universe_version_id, "instrument": instrument_id, "start": t0, "end": t2})

            market_request = MarketDataRequest(
                source="TEST_EXPORT", source_symbols=("ABC",), start=t0, end=t2,
                interval=timedelta(minutes=1),
            )
            payload = (
                "source,source_symbol,event_time,available_time,ingestion_time,effective_time,open,high,low,close,volume\n"
                "TEST_EXPORT,ABC,2026-11-20T14:30:00Z,2026-11-20T14:31:00Z,2026-11-20T14:32:00Z,,100,101,99,100,1000\n"
                "TEST_EXPORT,ABC,2026-11-20T14:31:00Z,2026-11-20T14:32:00Z,2026-11-20T14:33:00Z,,101,102,100,101,1100\n"
            ).encode()
            export = tmp_path / "lab-export.csv"
            export.write_bytes(payload)
            evidence = MarketDataFileEvidence(
                source="TEST_EXPORT",
                payload_sha256=hashlib.sha256(payload).hexdigest(),
                provider_contract_sha256="d" * 64,
                observed_at=t2 + timedelta(minutes=2),
            )
            provider_rights_review = ProviderRightsReview(
                source="TEST_EXPORT",
                market="USA",
                provider_account_sha256="8" * 64,
                provider_contract_sha256="d" * 64,
                decision_receipt_sha256="e" * 64,
                rights=(
                    ("MARKET_DATA_ACCESS", "GRANTED"),
                    ("RESEARCH_STORAGE", "GRANTED"),
                    ("PRIVATE_DASHBOARD_DISPLAY", "PENDING"),
                    ("DERIVED_ANALYTICS", "PENDING"),
                    ("BACKTESTING", "PENDING"),
                    ("PAPER_SIMULATION", "PENDING"),
                    ("BACKUP_RETENTION", "PENDING"),
                    ("EXCHANGE_LICENSING", "GRANTED"),
                ),
                valid_from=t0,
                valid_until=trusted_now + timedelta(days=31),
                retain_until=trusted_now + timedelta(days=30),
            )
            authorization = provider_rights_review.storage_authorization()
            plan = {
                "schema": "hope.market-data-export-plan.v1",
                "universe_version_id": str(universe_version_id),
                "source": "TEST_EXPORT",
                "window": {
                    "start": t0.isoformat(),
                    "end": t2.isoformat(),
                    "interval_seconds": 60,
                },
                "instruments": [
                    {
                        "source_symbol": "ABC",
                        "instrument_id": str(instrument_id),
                    }
                ],
            }
            plan_payload = json.dumps(
                plan, sort_keys=True, separators=(",", ":")
            ).encode()
            plan_path = tmp_path / "lab-plan.json"
            plan_path.write_bytes(plan_payload)
            qualification = qualify_provider_export(
                plan_path=plan_path,
                plan_sha256=hashlib.sha256(plan_payload).hexdigest(),
                export_path=export,
                export_sha256=evidence.payload_sha256,
                provider_contract_sha256=evidence.provider_contract_sha256,
                observed_at=evidence.observed_at,
            )
            with pytest.raises(ValueError, match="TRANSACTION_MUST_BE_OWNED"):
                ingest_verified_export_to_lab(
                    connection,
                    expected_database_name=database_name,
                    dataset_version_id=good_version_id,
                    universe_version_id=universe_version_id,
                    requests=(market_request,),
                    identity_map={("TEST_EXPORT", "ABC"): instrument_id},
                    export_path=export,
                    evidence=evidence,
                    provider_rights_review=provider_rights_review,
                    storage_authorization=authorization,
                    qualification_receipt=qualification,
                )
            transaction.commit()
            mismatched_qualification = deepcopy(qualification)
            mismatched_qualification["payload_sha256"] = "0" * 64
            with pytest.raises(ValueError, match="QUALIFICATION_RECEIPT_MISMATCH"):
                ingest_verified_export_to_lab(
                    connection,
                    expected_database_name=database_name,
                    dataset_version_id=qualification_failed_version_id,
                    universe_version_id=universe_version_id,
                    requests=(market_request,),
                    identity_map={("TEST_EXPORT", "ABC"): instrument_id},
                    export_path=tmp_path / "must-not-be-opened.csv",
                    evidence=evidence,
                    provider_rights_review=provider_rights_review,
                    storage_authorization=authorization,
                    qualification_receipt=mismatched_qualification,
                )
            assert connection.execute(text(
                "SELECT count(*) FROM market_data_coverage_manifests "
                "WHERE dataset_version_id=:id"
            ), {"id": qualification_failed_version_id}).scalar_one() == 0
            connection.rollback()

            india_review = ProviderRightsReview(
                source=provider_rights_review.source,
                market="INDIA",
                provider_account_sha256=(
                    provider_rights_review.provider_account_sha256
                ),
                provider_contract_sha256=(
                    provider_rights_review.provider_contract_sha256
                ),
                decision_receipt_sha256=(
                    provider_rights_review.decision_receipt_sha256
                ),
                rights=provider_rights_review.rights,
                valid_from=provider_rights_review.valid_from,
                valid_until=provider_rights_review.valid_until,
                retain_until=provider_rights_review.retain_until,
            )
            with pytest.raises(ValueError, match="MARKET_SCOPE_MISMATCH"):
                ingest_verified_export_to_lab(
                    connection,
                    expected_database_name=database_name,
                    dataset_version_id=market_failed_version_id,
                    universe_version_id=universe_version_id,
                    requests=(market_request,),
                    identity_map={("TEST_EXPORT", "ABC"): instrument_id},
                    export_path=tmp_path / "must-not-be-opened.csv",
                    evidence=evidence,
                    provider_rights_review=india_review,
                    storage_authorization=india_review.storage_authorization(),
                    qualification_receipt=qualification,
                )
            assert connection.execute(text(
                "SELECT count(*) FROM market_data_coverage_manifests "
                "WHERE dataset_version_id=:id"
            ), {"id": market_failed_version_id}).scalar_one() == 0
            connection.rollback()

            receipt = ingest_verified_export_to_lab(
                connection,
                expected_database_name=database_name,
                dataset_version_id=good_version_id,
                universe_version_id=universe_version_id,
                requests=(market_request,),
                identity_map={("TEST_EXPORT", "ABC"): instrument_id},
                export_path=export,
                evidence=evidence,
                provider_rights_review=provider_rights_review,
                storage_authorization=authorization,
                qualification_receipt=qualification,
            )
            assert receipt["bar_count"] == 2 and receipt["sealed"] is True
            assert receipt["paper_authority"] is False
            assert receipt["release_admission"] is False
            assert receipt["live_enabled"] is False
            assert receipt["display_permitted"] is False
            assert receipt["provider_payload_sha256"] == evidence.payload_sha256
            assert receipt["provider_contract_sha256"] == (
                evidence.provider_contract_sha256
            )
            assert receipt["qualification_receipt_sha256"] == (
                market_data_export_qualification_sha256(qualification)
            )
            assert receipt["provider_rights_review_sha256"] == (
                provider_rights_review_sha256(provider_rights_review)
            )
            assert validate_lab_import_receipt(receipt) == receipt
            manifest = connection.execute(
                text(
                    "SELECT manifest FROM market_data_coverage_manifests "
                    "WHERE dataset_version_id=:id"
                ),
                {"id": good_version_id},
            ).scalar_one()
            assert manifest["storage_authorization"]["decision_receipt_sha256"] == (
                provider_rights_review_sha256(provider_rights_review)
            )
            assert manifest["storage_authorization"]["retain_until"] == (
                authorization.retain_until.isoformat()
            )
            started_at = datetime.fromisoformat(receipt["authorization_started_at"])
            committed_at = datetime.fromisoformat(
                receipt["authorization_committed_at"]
            )
            assert trusted_now <= started_at <= committed_at
            assert committed_at < authorization.retain_until
            connection.rollback()

            with pytest.raises(ValueError, match="DATABASE_OID_MISMATCH"):
                inspect_provider_retention(
                    connection,
                    expected_database_name=database_name,
                    expected_database_oid=database_oid + 1,
                )

            retention_inventory = inspect_provider_retention(
                connection,
                expected_database_name=database_name,
                expected_database_oid=database_oid,
            )
            assert retention_inventory["database_oid"] == database_oid
            assert retention_inventory["provider_dataset_count"] == 1
            assert retention_inventory["expired_provider_dataset_count"] == 0
            assert retention_inventory["non_provider_dataset_count"] == 0
            assert retention_inventory["unmanifested_bar_dataset_count"] == 0
            assert retention_inventory["provider_payload_bytes_read"] == 0
            assert retention_inventory["database_mutation"] is False
            assert retention_inventory["deletion_authority"] is False
            logical_bar_keys_sha256 = hashlib.sha256(
                json.dumps(
                    [
                        {
                            "instrument_id": str(instrument_id),
                            "event_time": event_time.isoformat(),
                        }
                        for event_time in (t0, t1)
                    ],
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            universe_membership_sha256 = hashlib.sha256(
                json.dumps(
                    [
                        {
                            "instrument_id": str(instrument_id),
                            "valid_from": t0.isoformat(),
                            "valid_to": t2.isoformat(),
                        }
                    ],
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            assert retention_inventory["datasets"] == [
                {
                    "dataset_version_id": str(good_version_id),
                    "universe_version_id": str(universe_version_id),
                    "universe_declared_member_count": 1,
                    "universe_membership_sha256": universe_membership_sha256,
                    "manifest_sha256": receipt["manifest_sha256"],
                    "provider_rights_review_sha256": (
                        receipt["provider_rights_review_sha256"]
                    ),
                    "storage_authorization_sha256": (
                        receipt["storage_authorization_sha256"]
                    ),
                    "source": "TEST_EXPORT",
                    "market": "USA",
                    "retain_until": authorization.retain_until.isoformat(),
                    "bar_count": 2,
                    "logical_bar_keys_sha256": logical_bar_keys_sha256,
                    "retention_state": "RETAIN_UNTIL_DEADLINE",
                }
            ]

            wrong_source_review = ProviderRightsReview(
                source="OTHER_EXPORT",
                market="USA",
                provider_account_sha256="8" * 64,
                provider_contract_sha256="d" * 64,
                decision_receipt_sha256="f" * 64,
                rights=provider_rights_review.rights,
                valid_from=t0,
                valid_until=trusted_now + timedelta(days=31),
                retain_until=trusted_now + timedelta(days=30),
            )
            wrong_source_authorization = wrong_source_review.storage_authorization()
            with pytest.raises(ValueError, match="SOURCE_MISMATCH"):
                ingest_verified_export_to_lab(
                    connection,
                    expected_database_name=database_name,
                    dataset_version_id=source_failed_version_id,
                    universe_version_id=universe_version_id,
                    requests=(market_request,),
                    identity_map={("TEST_EXPORT", "ABC"): instrument_id},
                    export_path=export,
                    evidence=evidence,
                    provider_rights_review=wrong_source_review,
                    storage_authorization=wrong_source_authorization,
                    qualification_receipt=qualification,
                )
            assert connection.execute(text(
                "SELECT count(*) FROM market_data_coverage_manifests "
                "WHERE dataset_version_id=:id"
            ), {"id": source_failed_version_id}).scalar_one() == 0
            assert connection.execute(text(
                "SELECT count(*) FROM market_bars WHERE dataset_version_id=:id"
            ), {"id": source_failed_version_id}).scalar_one() == 0
            assert connection.execute(text(
                "SELECT immutable FROM dataset_versions WHERE dataset_version_id=:id"
            ), {"id": source_failed_version_id}).scalar_one() is False
            connection.rollback()

            export.write_bytes(payload + b"\n")
            with pytest.raises(ValueError, match="PAYLOAD_DIGEST_MISMATCH"):
                ingest_verified_export_to_lab(
                    connection,
                    expected_database_name=database_name,
                    dataset_version_id=failed_version_id,
                    universe_version_id=universe_version_id,
                    requests=(market_request,),
                    identity_map={("TEST_EXPORT", "ABC"): instrument_id},
                    export_path=export,
                    evidence=evidence,
                    provider_rights_review=provider_rights_review,
                    storage_authorization=authorization,
                    qualification_receipt=qualification,
                )
            assert connection.execute(text(
                "SELECT count(*) FROM market_data_coverage_manifests WHERE dataset_version_id=:id"
            ), {"id": failed_version_id}).scalar_one() == 0
            assert connection.execute(text(
                "SELECT count(*) FROM market_bars WHERE dataset_version_id=:id"
            ), {"id": failed_version_id}).scalar_one() == 0
            assert connection.execute(text(
                "SELECT immutable FROM dataset_versions WHERE dataset_version_id=:id"
            ), {"id": failed_version_id}).scalar_one() is False
            connection.rollback()

            export.write_bytes(payload)
            authorization_times = iter(
                (
                    trusted_now,
                    authorization.retain_until,
                )
            )
            monkeypatch.setattr(
                lab_import_module,
                "_authorization_time",
                lambda connection: next(authorization_times),
            )
            with pytest.raises(ValueError, match="RETENTION_EXPIRED"):
                ingest_verified_export_to_lab(
                    connection,
                    expected_database_name=database_name,
                    dataset_version_id=expired_version_id,
                    universe_version_id=universe_version_id,
                    requests=(market_request,),
                    identity_map={("TEST_EXPORT", "ABC"): instrument_id},
                    export_path=export,
                    evidence=evidence,
                    provider_rights_review=provider_rights_review,
                    storage_authorization=authorization,
                    qualification_receipt=qualification,
                )
            assert connection.execute(text(
                "SELECT count(*) FROM market_data_coverage_manifests "
                "WHERE dataset_version_id=:id"
            ), {"id": expired_version_id}).scalar_one() == 0
            assert connection.execute(text(
                "SELECT count(*) FROM market_bars WHERE dataset_version_id=:id"
            ), {"id": expired_version_id}).scalar_one() == 0
            assert connection.execute(text(
                "SELECT immutable FROM dataset_versions WHERE dataset_version_id=:id"
            ), {"id": expired_version_id}).scalar_one() is False
            connection.rollback()

            for relation in (
                "market_bars",
                "market_data_coverage_manifests",
                "dataset_versions",
                "datasets",
                "universe_versions",
                "universe_members",
            ):
                connection.execute(
                    text(f"CREATE TEMP TABLE {relation}(shadow_marker text)")
                )
            attacker_schema = f"retention_attacker_{uuid4().hex}"
            connection.execute(text(f"CREATE SCHEMA {attacker_schema}"))
            connection.execute(
                text(
                    f"CREATE FUNCTION {attacker_schema}.uuid_eq(uuid, uuid) "
                    "RETURNS boolean LANGUAGE sql IMMUTABLE STRICT "
                    "AS $$ SELECT false $$"
                )
            )
            connection.execute(
                text(
                    f"CREATE OPERATOR {attacker_schema}.= ("
                    f"FUNCTION = {attacker_schema}.uuid_eq, "
                    "LEFTARG = uuid, RIGHTARG = uuid)"
                )
            )
            connection.execute(
                text(
                    f"SET search_path TO {attacker_schema}, public, pg_catalog"
                )
            )
            connection.commit()

            assert connection.execute(
                text("SELECT CAST(:value AS uuid) = CAST(:value AS uuid)"),
                {"value": str(good_version_id)},
            ).scalar_one() is False
            connection.commit()

            shadow_safe_inventory = inspect_provider_retention(
                connection,
                expected_database_name=database_name,
                expected_database_oid=database_oid,
            )
            call_specific_fields = {"evaluated_at", "inventory_sha256"}
            assert {
                key: value
                for key, value in shadow_safe_inventory.items()
                if key not in call_specific_fields
            } == {
                key: value
                for key, value in retention_inventory.items()
                if key not in call_specific_fields
            }
        finally:
            if connection.in_transaction():
                connection.rollback()
