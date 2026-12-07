import hashlib
import inspect
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from hope.application.market_data.lab_import import (
    _canonical_lab_import_binding,
    ingest_verified_export_to_lab,
    validate_bound_lab_import_receipt,
    validate_lab_import_receipt,
)
from hope.application.market_data.export_qualification_receipt import (
    market_data_export_qualification_sha256,
)
from hope.infrastructure.market_data.file_provider import MarketDataFileEvidence
from hope.infrastructure.market_data.provider import MarketDataRequest
from hope.infrastructure.market_data.provider_rights import (
    ProviderRightsReview,
    provider_rights_review_sha256,
)
from hope.infrastructure.market_data.storage_authorization import (
    MarketDataStorageAuthorization,
    market_data_storage_authorization_sha256,
)
from hope.infrastructure.repositories.market_data_manifest import (
    build_market_data_manifest,
)


def receipt() -> dict[str, object]:
    started = datetime(2026, 12, 1, 12, tzinfo=UTC)
    value: dict[str, object] = {
        "schema": "hope.lab-market-data-import.v5",
        "database_name": "hope_market_lab",
        "dataset_version_id": str(UUID("11111111-1111-1111-1111-111111111111")),
        "universe_version_id": str(UUID("22222222-2222-2222-2222-222222222222")),
        "manifest_sha256": "a" * 64,
        "provider_payload_sha256": "b" * 64,
        "provider_contract_sha256": "c" * 64,
        "storage_authorization_sha256": "d" * 64,
        "provider_rights_review_sha256": "f" * 64,
        "qualification_receipt_sha256": "e" * 64,
        "retain_until": (started + timedelta(days=10)).isoformat(),
        "display_permitted": False,
        "authorization_started_at": started.isoformat(),
        "authorization_committed_at": (started + timedelta(seconds=1)).isoformat(),
        "bar_count": 6500,
        "sealed": True,
        "paper_authority": False,
        "release_admission": False,
        "live_enabled": False,
    }
    value["import_binding_sha256"] = hashlib.sha256(
        _canonical_lab_import_binding(value)
    ).hexdigest()
    return value


def bound_context():
    started = datetime(2026, 12, 1, 12, tzinfo=UTC)
    observed = started - timedelta(seconds=1)
    universe = UUID("22222222-2222-2222-2222-222222222222")
    evidence = MarketDataFileEvidence(
        source="TEST_EXPORT",
        payload_sha256="b" * 64,
        provider_contract_sha256="c" * 64,
        observed_at=observed,
    )
    review = ProviderRightsReview(
        source=evidence.source,
        market="USA",
        provider_account_sha256="8" * 64,
        provider_contract_sha256=evidence.provider_contract_sha256,
        decision_receipt_sha256="9" * 64,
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
        valid_from=started - timedelta(minutes=1),
        valid_until=started + timedelta(days=11),
        retain_until=started + timedelta(days=10),
    )
    authorization = review.storage_authorization()
    qualification = {
        "schema": "hope.market-data-export-qualification.v2",
        "export_preflight_status": "PASS",
        "persistence_performed": False,
        "paper_authority": False,
        "database_acceptance": False,
        "release_admission": False,
        "source": evidence.source,
        "universe_version_id": str(universe),
        "request_plan_sha256": "f" * 64,
        "payload_sha256": evidence.payload_sha256,
        "provider_contract_sha256": evidence.provider_contract_sha256,
        "manifest_sha256": "a" * 64,
        "bar_count": 1,
        "window_count": 1,
        "windows": [
            {
                "start": (observed - timedelta(minutes=2)).isoformat(),
                "end": (observed - timedelta(minutes=1)).isoformat(),
                "interval_seconds": 60,
            }
        ],
        "observed_at": observed.isoformat(),
    }
    instrument = UUID("33333333-3333-3333-3333-333333333333")
    request = MarketDataRequest(
        source=evidence.source,
        source_symbols=("ABC",),
        start=observed - timedelta(minutes=2),
        end=observed - timedelta(minutes=1),
        interval=timedelta(seconds=60),
    )
    manifest = build_market_data_manifest(
        universe,
        (request,),
        identity_map={(evidence.source, "ABC"): instrument},
        provider_evidence=evidence,
        provider_rights_review=review,
        storage_authorization=authorization,
    )
    qualification_manifest = dict(manifest)
    qualification_manifest.pop("provider_rights_review")
    qualification_manifest.pop("storage_authorization")
    qualification["manifest_sha256"] = hashlib.sha256(
        json.dumps(
            qualification_manifest, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    value = receipt()
    value.update(
        bar_count=1,
        manifest_sha256=hashlib.sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest(),
        storage_authorization_sha256=(
            market_data_storage_authorization_sha256(authorization)
        ),
        provider_rights_review_sha256=provider_rights_review_sha256(review),
        qualification_receipt_sha256=(
            market_data_export_qualification_sha256(qualification)
        ),
    )
    value["import_binding_sha256"] = hashlib.sha256(
        _canonical_lab_import_binding(value)
    ).hexdigest()
    return value, evidence, authorization, qualification, manifest


def test_receipt_binds_exact_payload_contract_and_authority_boundary():
    value = receipt()

    assert validate_lab_import_receipt(value) == value
    assert value["provider_payload_sha256"] != value["provider_contract_sha256"]
    assert value["paper_authority"] is value["release_admission"] is False


def test_importer_exposes_no_caller_controlled_authorization_clock():
    assert "authorization_clock" not in inspect.signature(
        ingest_verified_export_to_lab
    ).parameters


def test_legacy_v4_receipt_remains_canonically_validatable():
    value = receipt()
    value["schema"] = "hope.lab-market-data-import.v4"
    value.pop("provider_rights_review_sha256")
    value["import_binding_sha256"] = hashlib.sha256(
        _canonical_lab_import_binding(value)
    ).hexdigest()

    assert validate_lab_import_receipt(value) == value


@pytest.mark.parametrize(
    ("field", "replacement", "error"),
    [
        ("provider_payload_sha256", "e" * 64, "BINDING_INVALID"),
        ("provider_contract_sha256", "e" * 64, "BINDING_INVALID"),
        ("manifest_sha256", "e" * 64, "BINDING_INVALID"),
        ("storage_authorization_sha256", "e" * 64, "BINDING_INVALID"),
        ("provider_rights_review_sha256", "e" * 64, "BINDING_INVALID"),
        ("qualification_receipt_sha256", "f" * 64, "BINDING_INVALID"),
        ("bar_count", 6499, "BINDING_INVALID"),
        ("display_permitted", True, "BINDING_INVALID"),
        ("database_name", "hope", "PRODUCTION_DATABASE_FORBIDDEN"),
        ("paper_authority", True, "AUTHORITY_INVALID"),
        ("release_admission", True, "AUTHORITY_INVALID"),
        ("live_enabled", True, "AUTHORITY_INVALID"),
    ],
)
def test_receipt_rejects_bound_field_or_authority_tampering(field, replacement, error):
    value = deepcopy(receipt())
    value[field] = replacement

    with pytest.raises(ValueError, match=error):
        validate_lab_import_receipt(value)


def test_receipt_rejects_retention_expiry_and_unknown_fields():
    value = receipt()
    value["retain_until"] = value["authorization_committed_at"]
    with pytest.raises(ValueError, match="TIME_INVALID"):
        validate_lab_import_receipt(value)

    value = receipt()
    value["provider_private_note"] = "never expose"
    with pytest.raises(ValueError, match="RECEIPT_INVALID"):
        validate_lab_import_receipt(value)


def test_bound_receipt_matches_exact_external_authority_context():
    value, evidence, authorization, qualification, manifest = bound_context()

    assert validate_bound_lab_import_receipt(
        value,
        expected_database_name="hope_market_lab",
        expected_dataset_version_id=UUID("11111111-1111-1111-1111-111111111111"),
        expected_universe_version_id=UUID("22222222-2222-2222-2222-222222222222"),
        evidence=evidence,
        storage_authorization=authorization,
        qualification_receipt=qualification,
        persisted_manifest=manifest,
    ) == value


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("database_name", "hope_other_lab"),
        ("provider_payload_sha256", "0" * 64),
        ("provider_contract_sha256", "1" * 64),
        ("storage_authorization_sha256", "2" * 64),
        ("provider_rights_review_sha256", "4" * 64),
        ("qualification_receipt_sha256", "3" * 64),
        ("retain_until", datetime(2026, 12, 10, 12, tzinfo=UTC).isoformat()),
        ("display_permitted", True),
        ("bar_count", 6499),
    ],
)
def test_recomputed_self_binding_cannot_replace_external_authority(
    field, replacement
):
    value, evidence, authorization, qualification, manifest = bound_context()
    value[field] = replacement
    value["import_binding_sha256"] = hashlib.sha256(
        _canonical_lab_import_binding(value)
    ).hexdigest()
    assert validate_lab_import_receipt(value) == value

    with pytest.raises(ValueError, match="IMPORT_CONTEXT_MISMATCH"):
        validate_bound_lab_import_receipt(
            value,
            expected_database_name="hope_market_lab",
            expected_dataset_version_id=UUID(
                "11111111-1111-1111-1111-111111111111"
            ),
            expected_universe_version_id=UUID(
                "22222222-2222-2222-2222-222222222222"
            ),
            evidence=evidence,
            storage_authorization=authorization,
            qualification_receipt=qualification,
            persisted_manifest=manifest,
        )


def test_recomputed_manifest_digest_cannot_replace_persisted_manifest():
    value, evidence, authorization, qualification, manifest = bound_context()
    value["manifest_sha256"] = "0" * 64
    value["import_binding_sha256"] = hashlib.sha256(
        _canonical_lab_import_binding(value)
    ).hexdigest()
    assert validate_lab_import_receipt(value) == value

    with pytest.raises(ValueError, match="IMPORT_CONTEXT_MISMATCH"):
        validate_bound_lab_import_receipt(
            value,
            expected_database_name="hope_market_lab",
            expected_dataset_version_id=UUID(
                "11111111-1111-1111-1111-111111111111"
            ),
            expected_universe_version_id=UUID(
                "22222222-2222-2222-2222-222222222222"
            ),
            evidence=evidence,
            storage_authorization=authorization,
            qualification_receipt=qualification,
            persisted_manifest=manifest,
        )


def test_recomputed_unknown_manifest_semantics_are_rejected():
    value, evidence, authorization, qualification, manifest = bound_context()
    manifest["display_override"] = True
    value["manifest_sha256"] = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    value["import_binding_sha256"] = hashlib.sha256(
        _canonical_lab_import_binding(value)
    ).hexdigest()

    with pytest.raises(ValueError, match="MANIFEST_CONTEXT_MISMATCH"):
        validate_bound_lab_import_receipt(
            value,
            expected_database_name="hope_market_lab",
            expected_dataset_version_id=UUID(
                "11111111-1111-1111-1111-111111111111"
            ),
            expected_universe_version_id=UUID(
                "22222222-2222-2222-2222-222222222222"
            ),
            evidence=evidence,
            storage_authorization=authorization,
            qualification_receipt=qualification,
            persisted_manifest=manifest,
        )
