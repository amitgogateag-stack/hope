import copy
import json
from pathlib import Path

import pytest

from synthetic_receipt_bundle import (
    EXPECTED_RECEIPTS,
    ReceiptBundleError,
    verify_and_manifest,
)


SOURCE = "1" * 40
TESTED = "2" * 40


def _receipt(market: str, scenario: str) -> dict:
    filled = scenario == "FILLED"
    count = int(filled)
    currency = "INR" if market == "INDIA" else "USD"
    portfolio = (
        {"status": "AVAILABLE", "currency": currency}
        if filled
        else {"status": "UNAVAILABLE"}
    )
    return {
        "scope": "SYNTHETIC_LAB",
        "operational_paper": False,
        "live_enabled": False,
        "independent_production_admission": False,
        "release_commit": SOURCE,
        "source_commit": SOURCE,
        "tested_commit": TESTED,
        "market": market,
        "currency": currency,
        "scenario": scenario,
        "persisted_bars": 41,
        "pit_bars": 40,
        "max_volume_participation": "0.1",
        "walk_forward": [{"fold": 1}, {"fold": 2}],
        "portfolio": portfolio,
        "snapshot": {
            "deployed_commit": SOURCE,
            "provenance": {
                "synthetic_activity": True,
                "execution_authorized": False,
            },
            "projections": {
                "execution_ledger": {
                    "fills": count,
                    "applied_fills": count,
                    "fill_applications": count,
                    "accounting_receipts": count,
                    "fills_without_application": 0,
                    "applications_without_pnl": 0,
                }
            },
        },
    }


def _write(directory: Path, name: str, receipt: dict) -> None:
    raw = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
    (directory / name).write_bytes(raw + b"\n")


def _bundle(directory: Path) -> dict[str, dict]:
    receipts = {}
    for name in EXPECTED_RECEIPTS:
        parts = Path(name).stem.split("_")
        receipt = _receipt(parts[2], "_".join(parts[3:]))
        receipts[name] = receipt
        _write(directory, name, receipt)
    return receipts


def test_verifier_binds_complete_bundle_and_is_deterministic(tmp_path):
    _bundle(tmp_path)
    first = verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)
    first_bytes = (tmp_path / "SYNTHETIC_LAB_MANIFEST.json").read_bytes()
    second = verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)
    assert first == second
    assert first_bytes == (tmp_path / "SYNTHETIC_LAB_MANIFEST.json").read_bytes()
    assert set(first["receipts"]) == EXPECTED_RECEIPTS
    assert all(len(value) == 64 for value in first["receipts"].values())


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (lambda value: value.update(live_enabled=True), "LIVE_UNSAFE"),
        (lambda value: value.update(source_commit="3" * 40), "SOURCE_COMMIT_MISMATCH"),
        (
            lambda value: value.update(max_volume_participation="1"),
            "VOLUME_PARTICIPATION_INVALID",
        ),
        (
            lambda value: value["snapshot"]["provenance"].update(
                execution_authorized=True
            ),
            "EXECUTION_AUTHORITY_UNSAFE",
        ),
        (
            lambda value: value["snapshot"]["projections"]["execution_ledger"].update(
                fills_without_application=1
            ),
            "UNAPPLIED_FILLS",
        ),
    ],
)
def test_verifier_rejects_unsafe_or_inconsistent_receipt(tmp_path, mutation, reason):
    receipts = _bundle(tmp_path)
    name = "SYNTHETIC_LAB_INDIA_FILLED.json"
    changed = copy.deepcopy(receipts[name])
    mutation(changed)
    _write(tmp_path, name, changed)
    with pytest.raises(ReceiptBundleError, match=reason):
        verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)


def test_verifier_rejects_missing_or_extra_receipt(tmp_path):
    receipts = _bundle(tmp_path)
    missing = "SYNTHETIC_LAB_USA_NO_TRADE.json"
    (tmp_path / missing).unlink()
    with pytest.raises(ReceiptBundleError, match="RECEIPT_SET_MISMATCH"):
        verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)
    _write(tmp_path, missing, receipts[missing])
    (tmp_path / "unexpected.json").write_text("{}\n")
    with pytest.raises(ReceiptBundleError, match="RECEIPT_SET_MISMATCH"):
        verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)


def test_verifier_rejects_noncanonical_or_invalid_commit(tmp_path):
    _bundle(tmp_path)
    target = tmp_path / "SYNTHETIC_LAB_USA_RISK_BLOCKED.json"
    target.write_text(json.dumps(json.loads(target.read_text()), indent=2) + "\n")
    with pytest.raises(ReceiptBundleError, match="NON_CANONICAL"):
        verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)
    with pytest.raises(ReceiptBundleError, match="SOURCE_COMMIT_INVALID"):
        verify_and_manifest(tmp_path, source_commit="not-a-commit", tested_commit=TESTED)
