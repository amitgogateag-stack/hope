from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from hope.application.market_data.retention_inventory import (
    build_provider_retention_inventory,
    inspect_provider_retention,
)
from hope.infrastructure.market_data.file_provider import (
    MarketDataFileEvidence,
    market_data_file_evidence_payload,
)
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_payload,
)
from hope.infrastructure.market_data.storage_authorization import (
    market_data_storage_authorization_payload,
)
from hope.infrastructure.repositories.market_data_manifest import (
    manifest_evidence,
    manifest_universe_version_id,
)


NOW = datetime(2026, 12, 7, 7, tzinfo=UTC)
DATABASE_OID = 16_384
RIGHTS = (
    ("MARKET_DATA_ACCESS", "GRANTED"),
    ("RESEARCH_STORAGE", "GRANTED"),
    ("PRIVATE_DASHBOARD_DISPLAY", "PENDING"),
    ("DERIVED_ANALYTICS", "PENDING"),
    ("BACKTESTING", "PENDING"),
    ("PAPER_SIMULATION", "PENDING"),
    ("BACKUP_RETENTION", "PENDING"),
    ("EXCHANGE_LICENSING", "GRANTED"),
)


def _manifest(
    *,
    market: str,
    retain_until: datetime,
    bar_count: int = 10,
    rights: tuple[tuple[str, str], ...] = RIGHTS,
    observed_at: datetime = NOW - timedelta(days=2),
) -> dict[str, object]:
    source = f"SYNTHETIC_{market}_TEST_ONLY"
    evidence = MarketDataFileEvidence(
        source=source,
        payload_sha256="a" * 64,
        provider_contract_sha256="b" * 64,
        observed_at=observed_at,
    )
    review = ProviderRightsReview(
        source=source,
        market=market,
        provider_account_sha256="8" * 64,
        provider_contract_sha256="b" * 64,
        decision_receipt_sha256="c" * 64,
        rights=rights,
        valid_from=NOW - timedelta(days=10),
        valid_until=NOW + timedelta(days=10),
        retain_until=retain_until,
    )
    authorization = review.storage_authorization()
    return {
        "version": 2,
        "universe_version_id": "11111111-1111-1111-1111-111111111111",
        "windows": [
            {
                "source": source,
                "start": (NOW - timedelta(days=bar_count + 3)).isoformat(),
                "end": (NOW - timedelta(days=3)).isoformat(),
                "interval_seconds": 86400,
                "instruments": [
                    {
                        "source_symbol": f"{market}_TEST",
                        "instrument_id": "55555555-5555-5555-5555-555555555555",
                    }
                ],
            }
        ],
        "provider_evidence": market_data_file_evidence_payload(evidence),
        "provider_rights_review": provider_rights_review_payload(review),
        "storage_authorization": market_data_storage_authorization_payload(
            authorization
        ),
    }


def _row(
    dataset_version_id: str,
    manifest: dict[str, object],
    *,
    bar_count: int = 10,
    dataset_pit_certified: bool = True,
    dataset_source: str | None = None,
) -> dict[str, object]:
    manifest_hash = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    provider_evidence = manifest.get("provider_evidence")
    if dataset_source is None:
        dataset_source = (
            str(provider_evidence["source"])
            if type(provider_evidence) is dict
            else "SYNTHETIC_TEST_ONLY"
        )
    bar_keys: tuple[tuple[UUID, datetime], ...] = ()
    universe_members: tuple[tuple[UUID, None, None], ...] = ()
    if type(provider_evidence) is dict:
        expected_keys, _ = manifest_evidence(
            manifest,
            expected_source=str(provider_evidence["source"]),
        )
        bar_keys = tuple(
            sorted(expected_keys, key=lambda key: (str(key[0]), key[1]))
        )
        universe_members = tuple(
            (instrument_id, None, None)
            for instrument_id in sorted(
                {key[0] for key in expected_keys}, key=str
            )
        )
    return {
        "dataset_version_id": UUID(dataset_version_id),
        "manifest_hash": manifest_hash,
        "manifest": manifest,
        "persisted_universe_version_id": manifest_universe_version_id(manifest),
        "persisted_universe_pit_certified": True,
        "persisted_universe_declared_member_count": len(universe_members),
        "persisted_universe_members": universe_members,
        "immutable": True,
        "vintage_label": "sealed",
        "bar_count": bar_count,
        "dataset_pit_certified": dataset_pit_certified,
        "dataset_source": dataset_source,
        "bar_keys": bar_keys,
    }


def _rehash(row: dict[str, object]) -> None:
    manifest = row["manifest"]
    assert type(manifest) is dict
    row["manifest_hash"] = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _drop_review(row: dict[str, object]) -> None:
    manifest = row["manifest"]
    assert type(manifest) is dict
    manifest.pop("provider_rights_review")
    _rehash(row)


def test_inventory_is_exact_read_only_and_covers_india_and_usa() -> None:
    active = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(
            market="USA",
            retain_until=NOW + timedelta(days=1),
            bar_count=20,
        ),
        bar_count=20,
    )
    expired = _row(
        "22222222-2222-2222-2222-222222222222",
        _manifest(market="INDIA", retain_until=NOW),
        bar_count=10,
    )
    synthetic = _row(
        "44444444-4444-4444-4444-444444444444",
        {"version": 2, "universe_version_id": str(UUID(int=1)), "windows": []},
        bar_count=0,
    )

    report = build_provider_retention_inventory(
        database_name="hope_market_lab",
        database_oid=DATABASE_OID,
        evaluated_at=NOW,
        unmanifested_bar_dataset_count=0,
        rows=(active, expired, synthetic),
    )

    assert report["schema"] == "hope.provider-retention-inventory.v6"
    assert report["database_oid"] == DATABASE_OID
    assert report["provider_dataset_count"] == 2
    assert report["expired_provider_dataset_count"] == 1
    assert report["non_provider_dataset_count"] == 1
    assert report["unmanifested_bar_dataset_count"] == 0
    datasets = report["datasets"]
    assert isinstance(datasets, list)
    assert [item["market"] for item in datasets] == ["INDIA", "USA"]
    assert [item["universe_version_id"] for item in datasets] == [
        "11111111-1111-1111-1111-111111111111",
        "11111111-1111-1111-1111-111111111111",
    ]
    assert [item["universe_declared_member_count"] for item in datasets] == [1, 1]
    expected_membership_sha256 = hashlib.sha256(
        json.dumps(
            [
                {
                    "instrument_id": "55555555-5555-5555-5555-555555555555",
                    "valid_from": None,
                    "valid_to": None,
                }
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    assert [item["universe_membership_sha256"] for item in datasets] == [
        expected_membership_sha256,
        expected_membership_sha256,
    ]
    assert [item["retention_state"] for item in datasets] == [
        "DISPOSITION_REQUIRES_APPROVAL",
        "RETAIN_UNTIL_DEADLINE",
    ]
    assert report["provider_payload_bytes_read"] == 0
    assert report["database_mutation"] is False
    assert report["deletion_authority"] is False
    assert report["paper_authority"] is False
    assert report["live_enabled"] is False
    assert "payload_sha256" not in json.dumps(report)
    digest = report.pop("inventory_sha256")
    assert digest == hashlib.sha256(
        json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (lambda row: row.update(manifest_hash="f" * 64), "DIGEST_MISMATCH"),
        (_drop_review, "CONTEXT_INCOMPLETE"),
        (lambda row: row.update(immutable=False), "DATASET_NOT_SEALED"),
        (lambda row: row.update(bar_count=-1), "BAR_COUNT_INVALID"),
        (lambda row: row.update(bar_count=9), "COVERAGE_MISMATCH"),
        (
            lambda row: row.update(dataset_pit_certified=False),
            "DATASET_NOT_PIT_CERTIFIED",
        ),
        (
            lambda row: row.update(dataset_source="SUBSTITUTED_SOURCE"),
            "PROVIDER_CONTEXT_INVALID",
        ),
        (
            lambda row: row.update(persisted_universe_pit_certified=False),
            "UNIVERSE_NOT_PIT_CERTIFIED",
        ),
    ],
)
def test_inventory_fails_closed_on_untrusted_metadata(mutation, error) -> None:
    row = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(market="USA", retain_until=NOW + timedelta(days=1)),
    )
    mutation(row)
    with pytest.raises(ValueError, match=error):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(row,),
        )


def test_inventory_rejects_same_count_logical_key_substitution() -> None:
    row = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(market="USA", retain_until=NOW + timedelta(days=1)),
    )
    stored_bar_keys = row["bar_keys"]
    assert type(stored_bar_keys) is tuple
    bar_keys = list(stored_bar_keys)
    instrument_id, event_time = bar_keys[0]
    bar_keys[0] = (instrument_id, event_time - timedelta(hours=1))
    row["bar_keys"] = tuple(bar_keys)

    with pytest.raises(ValueError, match="COVERAGE_MISMATCH"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(row,),
        )


def test_inventory_rejects_persisted_universe_lineage_substitution() -> None:
    row = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(market="USA", retain_until=NOW + timedelta(days=1)),
    )
    row["persisted_universe_version_id"] = UUID(int=2)

    with pytest.raises(ValueError, match="UNIVERSE_VERSION_MISMATCH"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(row,),
        )


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda row: row.update(
                persisted_universe_declared_member_count=2
            ),
            "UNIVERSE_CARDINALITY_MISMATCH",
        ),
        (
            lambda row: row.update(
                persisted_universe_members=((UUID(int=2), None, None),)
            ),
            "UNIVERSE_MEMBERSHIP_MISMATCH",
        ),
        (
            lambda row: row.update(
                persisted_universe_members=(
                    (UUID("55555555-5555-5555-5555-555555555555"), NOW, None),
                )
            ),
            "UNIVERSE_MEMBERSHIP_MISMATCH",
        ),
    ],
)
def test_inventory_rejects_corrupt_relational_universe_snapshot(
    mutation, error
) -> None:
    row = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(market="USA", retain_until=NOW + timedelta(days=1)),
    )
    mutation(row)

    with pytest.raises(ValueError, match=error):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(row,),
        )


@pytest.mark.parametrize("state", ["PENDING", "DENIED", "REVOKED"])
def test_inventory_rejects_provider_data_without_acquisition_storage_grant(
    state: str,
) -> None:
    rights = tuple(
        (right, state if right == "RESEARCH_STORAGE" else value)
        for right, value in RIGHTS
    )
    row = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(
            market="USA",
            retain_until=NOW + timedelta(days=1),
            rights=rights,
        ),
    )

    with pytest.raises(ValueError, match="ACQUISITION_NOT_AUTHORIZED"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(row,),
        )


def test_inventory_rejects_provider_evidence_from_after_database_clock() -> None:
    row = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(
            market="USA",
            retain_until=NOW + timedelta(days=1),
            observed_at=NOW + timedelta(microseconds=1),
        ),
    )

    with pytest.raises(ValueError, match="EVIDENCE_FROM_FUTURE"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(row,),
        )


@pytest.mark.parametrize(
    ("bar_keys", "error"),
    [
        ([], "BAR_KEYS_INVALID"),
        (((UUID(int=1), NOW.replace(tzinfo=None)),), "BAR_KEYS_INVALID"),
        (((UUID(int=1), NOW), (UUID(int=1), NOW)), "BAR_KEYS_DUPLICATE"),
    ],
)
def test_inventory_rejects_invalid_or_duplicate_bar_keys(bar_keys, error) -> None:
    row = _row(
        "33333333-3333-3333-3333-333333333333",
        _manifest(market="USA", retain_until=NOW + timedelta(days=1)),
    )
    row["bar_keys"] = bar_keys
    with pytest.raises(ValueError, match=error):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(row,),
        )


@pytest.mark.parametrize("count", [1, 2])
def test_inventory_refuses_bar_dataset_without_coverage_manifest(count: int) -> None:
    with pytest.raises(ValueError, match="UNMANIFESTED_BARS"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=count,
            rows=(),
        )


@pytest.mark.parametrize("count", [-1, True, 1.5, "0"])
def test_inventory_rejects_invalid_unmanifested_dataset_count(count: object) -> None:
    with pytest.raises(ValueError, match="UNMANIFESTED_COUNT_INVALID"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=count,  # type: ignore[arg-type]
            rows=(),
        )


def test_inventory_rejects_production_and_caller_clock_or_connection_substitutes() -> None:
    with pytest.raises(ValueError, match="DATABASE_OID_INVALID"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=0,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(),
        )
    with pytest.raises(ValueError, match="PRODUCTION_DATABASE_FORBIDDEN"):
        build_provider_retention_inventory(
            database_name="hope",
            database_oid=DATABASE_OID,
            evaluated_at=NOW,
            unmanifested_bar_dataset_count=0,
            rows=(),
        )
    with pytest.raises(ValueError, match="EVALUATED_AT_INVALID"):
        build_provider_retention_inventory(
            database_name="hope_market_lab",
            database_oid=DATABASE_OID,
            evaluated_at=NOW.replace(tzinfo=None),
            unmanifested_bar_dataset_count=0,
            rows=(),
        )
    with pytest.raises(TypeError, match="CONNECTION_REQUIRED"):
        inspect_provider_retention(
            object(),  # type: ignore[arg-type]
            expected_database_name="hope_market_lab",
            expected_database_oid=DATABASE_OID,
        )
