"""Fail-closed verifier for disposable synthetic-chain CI receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any


MARKETS = {"INDIA": "INR", "USA": "USD"}
SCENARIOS = {"FILLED", "NO_TRADE", "RISK_BLOCKED"}
EXPECTED_RECEIPTS = {
    f"SYNTHETIC_LAB_{market}_{scenario}.json"
    for market in MARKETS
    for scenario in SCENARIOS
}
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")


class ReceiptBundleError(ValueError):
    """The receipt bundle is incomplete, unsafe, or provenance-inconsistent."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ReceiptBundleError(reason)


def _commit(value: str, name: str) -> str:
    _require(bool(COMMIT_PATTERN.fullmatch(value)), f"{name}_INVALID")
    return value


def _canonical_receipt(path: Path) -> tuple[dict[str, Any], bytes]:
    raw = path.read_bytes()
    try:
        receipt = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReceiptBundleError(f"{path.name}:JSON_INVALID") from exc
    _require(type(receipt) is dict, f"{path.name}:ROOT_INVALID")
    canonical = json.dumps(
        receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode() + b"\n"
    _require(raw == canonical, f"{path.name}:NON_CANONICAL")
    return receipt, raw


def _verify_receipt(
    path: Path, receipt: dict[str, Any], source_commit: str, tested_commit: str
) -> None:
    parts = path.stem.split("_")
    _require(len(parts) >= 4, f"{path.name}:NAME_INVALID")
    market = parts[2]
    scenario = "_".join(parts[3:])
    _require(market in MARKETS, f"{path.name}:MARKET_INVALID")
    _require(scenario in SCENARIOS, f"{path.name}:SCENARIO_INVALID")
    _require(receipt.get("market") == market, f"{path.name}:MARKET_MISMATCH")
    _require(receipt.get("scenario") == scenario, f"{path.name}:SCENARIO_MISMATCH")
    _require(receipt.get("currency") == MARKETS[market], f"{path.name}:CURRENCY_MISMATCH")

    for field in ("release_commit", "source_commit"):
        _require(receipt.get(field) == source_commit, f"{path.name}:{field.upper()}_MISMATCH")
    _require(
        receipt.get("tested_commit") == tested_commit,
        f"{path.name}:TESTED_COMMIT_MISMATCH",
    )
    snapshot = receipt.get("snapshot")
    _require(type(snapshot) is dict, f"{path.name}:SNAPSHOT_INVALID")
    _require(
        snapshot.get("deployed_commit") == source_commit,
        f"{path.name}:SNAPSHOT_COMMIT_MISMATCH",
    )

    _require(receipt.get("scope") == "SYNTHETIC_LAB", f"{path.name}:SCOPE_INVALID")
    _require(receipt.get("operational_paper") is False, f"{path.name}:PAPER_UNSAFE")
    _require(receipt.get("live_enabled") is False, f"{path.name}:LIVE_UNSAFE")
    _require(
        receipt.get("independent_production_admission") is False,
        f"{path.name}:ADMISSION_UNSAFE",
    )
    provenance = snapshot.get("provenance")
    _require(type(provenance) is dict, f"{path.name}:PROVENANCE_INVALID")
    _require(
        provenance.get("synthetic_activity") is True,
        f"{path.name}:SYNTHETIC_LABEL_MISSING",
    )
    _require(
        provenance.get("execution_authorized") is False,
        f"{path.name}:EXECUTION_AUTHORITY_UNSAFE",
    )
    _require(receipt.get("persisted_bars") == 41, f"{path.name}:BAR_COUNT_INVALID")
    _require(receipt.get("pit_bars") == 40, f"{path.name}:PIT_COUNT_INVALID")
    _require(
        receipt.get("max_volume_participation") == "0.1",
        f"{path.name}:VOLUME_PARTICIPATION_INVALID",
    )
    folds = receipt.get("walk_forward")
    _require(type(folds) is list and len(folds) == 2, f"{path.name}:FOLDS_INVALID")

    projections = snapshot.get("projections")
    _require(type(projections) is dict, f"{path.name}:PROJECTIONS_INVALID")
    ledger = projections.get("execution_ledger")
    _require(type(ledger) is dict, f"{path.name}:LEDGER_INVALID")
    expected = 1 if scenario == "FILLED" else 0
    for field in ("fills", "applied_fills", "fill_applications", "accounting_receipts"):
        _require(ledger.get(field) == expected, f"{path.name}:{field.upper()}_INVALID")
    _require(
        ledger.get("fills_without_application") == 0,
        f"{path.name}:UNAPPLIED_FILLS",
    )
    _require(
        ledger.get("applications_without_pnl") == 0,
        f"{path.name}:UNACCOUNTED_APPLICATIONS",
    )
    portfolio = receipt.get("portfolio")
    _require(type(portfolio) is dict, f"{path.name}:PORTFOLIO_INVALID")
    expected_status = "AVAILABLE" if expected else "UNAVAILABLE"
    _require(
        portfolio.get("status") == expected_status,
        f"{path.name}:PORTFOLIO_STATUS_INVALID",
    )
    if expected:
        _require(
            portfolio.get("currency") == MARKETS[market],
            f"{path.name}:PORTFOLIO_CURRENCY_MISMATCH",
        )


def verify_and_manifest(
    directory: Path, *, source_commit: str, tested_commit: str
) -> dict[str, Any]:
    """Verify the exact six-receipt set and atomically publish its digest manifest."""
    source_commit = _commit(source_commit, "SOURCE_COMMIT")
    tested_commit = _commit(tested_commit, "TESTED_COMMIT")
    observed = {path.name for path in directory.glob("*.json")}
    observed.discard("SYNTHETIC_LAB_MANIFEST.json")
    _require(observed == EXPECTED_RECEIPTS, "RECEIPT_SET_MISMATCH")
    digests: dict[str, str] = {}
    for name in sorted(EXPECTED_RECEIPTS):
        path = directory / name
        receipt, raw = _canonical_receipt(path)
        _verify_receipt(path, receipt, source_commit, tested_commit)
        digests[name] = hashlib.sha256(raw).hexdigest()

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "scope": "SYNTHETIC_LAB_RECEIPT_BUNDLE",
        "source_commit": source_commit,
        "tested_commit": tested_commit,
        "operational_paper": False,
        "live_enabled": False,
        "independent_production_admission": False,
        "receipts": digests,
    }
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    temporary = directory / ".SYNTHETIC_LAB_MANIFEST.json.tmp"
    target = directory / "SYNTHETIC_LAB_MANIFEST.json"
    temporary.write_bytes(payload)
    os.replace(temporary, target)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--tested-commit", required=True)
    args = parser.parse_args()
    manifest = verify_and_manifest(
        args.directory,
        source_commit=args.source_commit,
        tested_commit=args.tested_commit,
    )
    print(json.dumps(manifest, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
