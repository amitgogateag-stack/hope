"""Fail-closed verifier for disposable synthetic-chain CI receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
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
DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ReceiptBundleError(ValueError):
    """The receipt bundle is incomplete, unsafe, or provenance-inconsistent."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ReceiptBundleError(reason)


def _commit(value: str, name: str) -> str:
    _require(bool(COMMIT_PATTERN.fullmatch(value)), f"{name}_INVALID")
    return value


def _digest(value: object, reason: str) -> str:
    _require(type(value) is str and bool(DIGEST_PATTERN.fullmatch(value)), reason)
    return value


def _decimal(value: object, reason: str) -> Decimal:
    _require(type(value) is str, reason)
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ReceiptBundleError(reason) from exc
    _require(parsed.is_finite(), reason)
    return parsed


def _instant(value: object, reason: str) -> datetime:
    _require(type(value) is str, reason)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ReceiptBundleError(reason) from exc
    _require(parsed.tzinfo is not None and parsed.utcoffset() is not None, reason)
    return parsed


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
        receipt.get("reconciliation_receipts") == 1,
        f"{path.name}:RECONCILIATION_INVALID",
    )
    _require(
        receipt.get("max_volume_participation") == "0.1",
        f"{path.name}:VOLUME_PARTICIPATION_INVALID",
    )
    folds = receipt.get("walk_forward")
    _require(type(folds) is list and len(folds) == 2, f"{path.name}:FOLDS_INVALID")
    expected = 1 if scenario == "FILLED" else 0
    previous_test_end: datetime | None = None
    for fold in folds:
        _require(type(fold) is dict, f"{path.name}:FOLD_INVALID")
        train_end = _instant(fold.get("train_end"), f"{path.name}:FOLD_TIME_INVALID")
        test_start = _instant(fold.get("test_start"), f"{path.name}:FOLD_TIME_INVALID")
        test_end = _instant(fold.get("test_end"), f"{path.name}:FOLD_TIME_INVALID")
        _require(train_end < test_start <= test_end, f"{path.name}:FOLD_LOOKAHEAD")
        _require(
            previous_test_end is None or previous_test_end < test_start,
            f"{path.name}:FOLD_OVERLAP",
        )
        previous_test_end = test_end
        _require(fold.get("fill_count") == expected, f"{path.name}:FOLD_FILL_INVALID")
        _decimal(fold.get("total_return"), f"{path.name}:FOLD_RETURN_INVALID")

    indicators = receipt.get("technical_indicators")
    _require(type(indicators) is dict, f"{path.name}:INDICATORS_INVALID")
    _require(indicators.get("input_count") == 40, f"{path.name}:INDICATOR_COUNT_INVALID")
    indicator_digest = _digest(
        indicators.get("inputs_sha256"), f"{path.name}:INDICATOR_DIGEST_INVALID"
    )
    _require(
        receipt.get("inputs_sha256") == indicator_digest,
        f"{path.name}:INDICATOR_BINDING_INVALID",
    )
    expected_indicators = {
        "close": Decimal(100),
        "ema": Decimal(100),
        "rsi": Decimal(50),
        "macd": Decimal(0),
        "macd_signal": Decimal(0),
        "macd_histogram": Decimal(0),
        "atr": Decimal(2),
        "momentum_return": Decimal(0),
    }
    for field, expected_value in expected_indicators.items():
        _require(
            _decimal(
                indicators.get(field), f"{path.name}:{field.upper()}_INVALID"
            )
            == expected_value,
            f"{path.name}:{field.upper()}_CONTRADICTION",
        )
    indicator_event = _instant(
        indicators.get("event_time"), f"{path.name}:INDICATOR_TIME_INVALID"
    )
    indicator_available = _instant(
        indicators.get("available_time"), f"{path.name}:INDICATOR_TIME_INVALID"
    )
    _require(
        indicator_event <= indicator_available,
        f"{path.name}:INDICATOR_TIME_INVALID",
    )

    provider = receipt.get("synthetic_provider")
    _require(type(provider) is dict, f"{path.name}:PROVIDER_EVIDENCE_INVALID")
    _require(
        provider.get("display_authorized") is True,
        f"{path.name}:DISPLAY_AUTHORIZATION_MISSING",
    )
    _digest(
        provider.get("qualification_receipt_sha256"),
        f"{path.name}:QUALIFICATION_DIGEST_INVALID",
    )
    _digest(
        provider.get("import_binding_sha256"),
        f"{path.name}:IMPORT_DIGEST_INVALID",
    )

    summary = receipt.get("research_summary")
    _require(type(summary) is dict, f"{path.name}:RESEARCH_SUMMARY_INVALID")
    _require(summary.get("fills") == expected, f"{path.name}:RESEARCH_FILL_INVALID")
    _require(
        summary.get("decisions") == int(scenario != "NO_TRADE"),
        f"{path.name}:RESEARCH_DECISION_INVALID",
    )
    total_return = _decimal(
        summary.get("total_return"), f"{path.name}:RESEARCH_RETURN_INVALID"
    )
    execution = receipt.get("simulated_execution")
    _require(type(execution) is dict, f"{path.name}:EXECUTION_EVIDENCE_INVALID")
    signals = execution.get("signals")
    orders = execution.get("orders")
    _require(
        type(signals) is list
        and type(orders) is list
        and len(signals) == expected
        and len(orders) == expected,
        f"{path.name}:EXECUTION_EVIDENCE_INVALID",
    )
    _require(
        receipt.get("reviewer_authority") == "EXPLICIT_TEST_MODEL"
        and receipt.get("other_stage_scope")
        == "EXPLICIT_TEST_REVIEW_MODEL_NOT_STAGE_QUALIFICATION"
        and receipt.get("strategy_qualification")
        == "NOT_QUALIFIED; synthetic smoke hypothesis only",
        f"{path.name}:SYNTHETIC_SCOPE_INVALID",
    )

    projections = snapshot.get("projections")
    _require(type(projections) is dict, f"{path.name}:PROJECTIONS_INVALID")
    ledger = projections.get("execution_ledger")
    _require(type(ledger) is dict, f"{path.name}:LEDGER_INVALID")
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
        cash = _decimal(portfolio.get("cash"), f"{path.name}:PORTFOLIO_CASH_INVALID")
        equity = _decimal(
            portfolio.get("equity"), f"{path.name}:PORTFOLIO_EQUITY_INVALID"
        )
        commissions = _decimal(
            portfolio.get("commissions"),
            f"{path.name}:PORTFOLIO_COMMISSION_INVALID",
        )
        pnl = _decimal(portfolio.get("pnl"), f"{path.name}:PORTFOLIO_PNL_INVALID")
        positions = portfolio.get("positions")
        _require(
            type(positions) is dict
            and len(positions) == 1
            and tuple(positions.values()) == ("2",),
            f"{path.name}:PORTFOLIO_POSITION_INVALID",
        )
        _require(cash == Decimal("799.75996"), f"{path.name}:CASH_CONTRADICTION")
        _require(equity == Decimal("999.75996"), f"{path.name}:EQUITY_CONTRADICTION")
        _require(
            commissions == Decimal("0.20004"),
            f"{path.name}:COMMISSION_CONTRADICTION",
        )
        _require(pnl == Decimal("-0.24004"), f"{path.name}:PNL_CONTRADICTION")
        _require(
            total_return == pnl / Decimal(1000),
            f"{path.name}:RETURN_PNL_CONTRADICTION",
        )
    else:
        _require(set(portfolio) == {"status"}, f"{path.name}:INVENTED_PORTFOLIO")

    market_data = projections.get("market_data")
    _require(
        type(market_data) is dict
        and market_data.get("status") == "AVAILABLE"
        and market_data.get("bar_count") == 41,
        f"{path.name}:MARKET_DATA_INVALID",
    )
    _require(
        _instant(
            market_data.get("latest_event_at"),
            f"{path.name}:MARKET_TIME_INVALID",
        )
        >= indicator_event,
        f"{path.name}:MARKET_TIME_CONTRADICTION",
    )
    refresh = receipt.get("dashboard_refresh")
    _require(type(refresh) is dict, f"{path.name}:REFRESH_INVALID")
    before = refresh.get("before_research")
    after = refresh.get("after_research")
    _require(type(before) is dict and type(after) is dict, f"{path.name}:REFRESH_INVALID")
    for observed in (before, after):
        observed_provenance = observed.get("provenance")
        _require(
            observed.get("deployed_commit") == source_commit
            and type(observed_provenance) is dict
            and observed_provenance.get("data_classification") == "DISPOSABLE_LAB"
            and observed_provenance.get("synthetic_activity") is True
            and observed_provenance.get("execution_authorized") is False
            and observed_provenance.get("live_enabled") is False,
            f"{path.name}:REFRESH_PROVENANCE_INVALID",
        )
    _require(
        before["provenance"].get("database_identity_sha256")
        == after["provenance"].get("database_identity_sha256")
        == provenance.get("database_identity_sha256"),
        f"{path.name}:REFRESH_DATABASE_MISMATCH",
    )
    _require(
        before.get("research", {}).get("run_count") == 0
        and after.get("research") == snapshot.get("research")
        and after.get("research", {}).get("run_count") == 2,
        f"{path.name}:REFRESH_COUNT_MISMATCH",
    )
    _require(
        _instant(before.get("generated_at"), f"{path.name}:REFRESH_TIME_INVALID")
        < _instant(after.get("generated_at"), f"{path.name}:REFRESH_TIME_INVALID"),
        f"{path.name}:REFRESH_TIME_INVALID",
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
