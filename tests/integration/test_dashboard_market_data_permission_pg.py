"""PostgreSQL proof that dashboard market metadata requires display permission."""

import hashlib
import json

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from hope.api.dashboard_snapshot import _market_data_projection
from hope.domain.market_data.models import MarketBar
from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
)
from hope.infrastructure.postgres.migrations import apply_migrations
from hope.infrastructure.repositories.market_bars import SqlAlchemyMarketBarSink
from hope.infrastructure.repositories.market_data_finalizer import (
    SqlAlchemyMarketDataVersionFinalizer,
)
from hope.infrastructure.repositories.market_data_manifest import (
    SqlAlchemyMarketDataCoverageManifestRepository,
    build_market_data_manifest,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def dashboard_permission_schema(postgres_engine):
    schema = "dashboard_permission_" + uuid4().hex
    with postgres_engine.begin() as connection:
        connection.execute(
            text("CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public")
        )
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        connection.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
        apply_migrations(connection, Path(__file__).resolve().parents[2] / "migrations")
    try:
        yield schema
    finally:
        with postgres_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def _seed_sealed_provider_dataset(
    connection,
    *,
    display_permitted,
    authorization_source_override=None,
):
    observed_at = connection.execute(text("SELECT CURRENT_TIMESTAMP")).scalar_one()
    event_time = observed_at - timedelta(days=2)
    end_time = event_time + timedelta(days=1)
    dataset_id, version_id = uuid4(), uuid4()
    universe_id, universe_version_id = uuid4(), uuid4()
    instrument_id = uuid4()
    source = "SYNTHETIC_TEST_ONLY"
    connection.execute(
        text(
            "INSERT INTO instruments(instrument_id,canonical_symbol,exchange,status) "
            "VALUES (:id,'SYNTHETIC','TEST','ACTIVE')"
        ),
        {"id": instrument_id},
    )
    connection.execute(
        text(
            "INSERT INTO datasets(dataset_id,name,source,pit_certified) "
            "VALUES (:id,'synthetic-dashboard-permission',:source,TRUE)"
        ),
        {"id": dataset_id, "source": source},
    )
    connection.execute(
        text(
            "INSERT INTO dataset_versions(dataset_version_id,dataset_id,version,vintage_label,immutable) "
            "VALUES (:id,:dataset,'synthetic-v1','staging',FALSE)"
        ),
        {"id": version_id, "dataset": dataset_id},
    )
    connection.execute(
        text(
            "INSERT INTO universes(universe_id,name) VALUES (:id,'synthetic-permission')"
        ),
        {"id": universe_id},
    )
    connection.execute(
        text(
            "INSERT INTO universe_versions(universe_version_id,universe_id,version,pit_certified,declared_member_count) "
            "VALUES (:id,:universe,'synthetic-v1',TRUE,1)"
        ),
        {"id": universe_version_id, "universe": universe_id},
    )
    connection.execute(
        text(
            "INSERT INTO universe_members(universe_version_id,instrument_id,valid_from,valid_to) "
            "VALUES (:universe,:instrument,:start,:end)"
        ),
        {
            "universe": universe_version_id,
            "instrument": instrument_id,
            "start": event_time,
            "end": end_time,
        },
    )
    request = MarketDataRequest(
        source=source,
        source_symbols=("SYNTHETIC",),
        start=event_time,
        end=end_time,
        interval=timedelta(days=1),
    )
    identities = {(source, "SYNTHETIC"): instrument_id}
    evidence = MarketDataFileEvidence(
        source=source,
        payload_sha256="a" * 64,
        provider_contract_sha256="b" * 64,
        observed_at=end_time,
    )
    authorization = MarketDataStorageAuthorization(
        source=source,
        provider_contract_sha256="b" * 64,
        decision_receipt_sha256="c" * 64,
        permission_state="GRANTED",
        usage_scope="RESEARCH_STORAGE",
        valid_from=observed_at - timedelta(days=1),
        valid_until=observed_at + timedelta(days=2),
        retain_until=observed_at + timedelta(days=1),
        display_permitted=display_permitted,
    )
    if authorization_source_override is None:
        SqlAlchemyMarketDataCoverageManifestRepository(connection).declare(
            version_id,
            universe_version_id,
            (request,),
            identity_map=identities,
            provider_evidence=evidence,
            storage_authorization=authorization,
        )
    else:
        manifest = build_market_data_manifest(
            universe_version_id,
            (request,),
            identity_map=identities,
            provider_evidence=evidence,
            storage_authorization=authorization,
        )
        # Model already-persisted legacy/compromised evidence without disabling
        # the append-only trigger merely to arrange this defensive-read fixture.
        declared_authorization = manifest["storage_authorization"]
        assert isinstance(declared_authorization, dict)
        declared_authorization["source"] = authorization_source_override
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        connection.execute(
            text(
                "INSERT INTO market_data_coverage_manifests("
                "dataset_version_id,universe_version_id,manifest_hash,manifest) "
                "VALUES (:version_id,:universe_version_id,:manifest_hash,CAST(:manifest AS JSONB))"
            ),
            {
                "version_id": version_id,
                "universe_version_id": universe_version_id,
                "manifest_hash": hashlib.sha256(canonical.encode()).hexdigest(),
                "manifest": canonical,
            },
        )
    SqlAlchemyMarketBarSink(connection).append(
        version_id,
        (
            MarketBar(
                instrument_id=str(instrument_id),
                event_time=event_time,
                available_time=event_time,
                ingestion_time=event_time,
                open=Decimal(100),
                high=Decimal(101),
                low=Decimal(99),
                close=Decimal(100),
                volume=Decimal(1000),
            ),
        ),
    )
    if authorization_source_override is None:
        SqlAlchemyMarketDataVersionFinalizer(connection).finalize(
            version_id,
            (request,),
            identity_map=identities,
            provider_evidence=evidence,
            storage_authorization=authorization,
        )
    else:
        connection.execute(
            text(
                "UPDATE dataset_versions SET immutable=TRUE,vintage_label='sealed' "
                "WHERE dataset_version_id=:version_id"
            ),
            {"version_id": version_id},
        )
    return observed_at, version_id


@pytest.mark.parametrize("display_permitted", [True, False])
def test_dashboard_postgres_obeys_separate_provider_display_permission(
    postgres_engine,
    dashboard_permission_schema,
    display_permitted,
):
    with postgres_engine.begin() as connection:
        connection.execute(
            text(f'SET LOCAL search_path TO "{dashboard_permission_schema}", public')
        )
        observed_at, _ = _seed_sealed_provider_dataset(
            connection,
            display_permitted=display_permitted,
        )
        projection = _market_data_projection(connection, observed_at)

        if display_permitted:
            assert projection == {
                "bar_count": 1,
                "latest_event_at": (observed_at - timedelta(days=2)).isoformat(),
                "latest_available_at": (observed_at - timedelta(days=2)).isoformat(),
                "freshness_policy": "UNKNOWN",
            }
        else:
            assert projection == {"status": "UNAVAILABLE"}


def test_dashboard_postgres_rejects_corrupted_authorization_source(
    postgres_engine,
    dashboard_permission_schema,
):
    with postgres_engine.begin() as connection:
        connection.execute(
            text(f'SET LOCAL search_path TO "{dashboard_permission_schema}", public')
        )
        observed_at, _ = _seed_sealed_provider_dataset(
            connection,
            display_permitted=True,
            authorization_source_override="OTHER",
        )

        assert _market_data_projection(connection, observed_at) == {
            "status": "UNAVAILABLE"
        }
