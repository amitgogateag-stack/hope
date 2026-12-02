from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from hope.application.market_data.lab_import import (
    _canonical_lab_import_binding,
    validate_lab_import_receipt,
)


def receipt() -> dict[str, object]:
    import hashlib

    started = datetime(2026, 12, 1, 12, tzinfo=UTC)
    value: dict[str, object] = {
        "schema": "hope.lab-market-data-import.v4",
        "database_name": "hope_market_lab",
        "dataset_version_id": str(UUID("11111111-1111-1111-1111-111111111111")),
        "universe_version_id": str(UUID("22222222-2222-2222-2222-222222222222")),
        "manifest_sha256": "a" * 64,
        "provider_payload_sha256": "b" * 64,
        "provider_contract_sha256": "c" * 64,
        "storage_authorization_sha256": "d" * 64,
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


def test_receipt_binds_exact_payload_contract_and_authority_boundary():
    value = receipt()

    assert validate_lab_import_receipt(value) == value
    assert value["provider_payload_sha256"] != value["provider_contract_sha256"]
    assert value["paper_authority"] is value["release_admission"] is False


@pytest.mark.parametrize(
    ("field", "replacement", "error"),
    [
        ("provider_payload_sha256", "e" * 64, "BINDING_INVALID"),
        ("provider_contract_sha256", "e" * 64, "BINDING_INVALID"),
        ("manifest_sha256", "e" * 64, "BINDING_INVALID"),
        ("storage_authorization_sha256", "e" * 64, "BINDING_INVALID"),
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
