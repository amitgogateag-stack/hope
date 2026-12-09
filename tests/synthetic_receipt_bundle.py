"""Fail-closed verifier for disposable synthetic-chain CI receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from itertools import islice
from pathlib import Path
from typing import Any

MARKETS = {"INDIA": "INR", "USA": "USD"}
SCENARIOS = {"FILLED", "NO_TRADE", "RISK_BLOCKED"}
RISK_REASONS = {
    "CONCENTRATION_CONTEXT_REQUIRED",
    "INTELLIGENCE_ENTRY_REVIEW_REQUIRED",
    "MAX_CONCENTRATION_EXPOSURE_EXCEEDED",
    "MAX_DAILY_LOSS_REACHED",
    "MAX_DRAWDOWN_REACHED",
    "MAX_GROSS_EXPOSURE_EXCEEDED",
    "MAX_OPEN_POSITIONS_EXCEEDED",
    "MAX_POSITION_NOTIONAL_EXCEEDED",
    "MAX_STRATEGY_EXPOSURE_EXCEEDED",
    "OTHER",
}
EXPECTED_RECEIPTS = {
    f"SYNTHETIC_LAB_{market}_{scenario}.json"
    for market in MARKETS
    for scenario in SCENARIOS
}
MANIFEST_NAME = "SYNTHETIC_LAB_MANIFEST.json"
MAX_RECEIPT_BYTES = 100_000
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
RECEIPT_FIELDS = {
    "cost_assumptions",
    "currency",
    "dashboard_refresh",
    "independent_production_admission",
    "inputs_sha256",
    "live_enabled",
    "manifest_sha256",
    "market",
    "max_volume_participation",
    "operational_paper",
    "other_stage_scope",
    "persisted_bars",
    "pit_bars",
    "portfolio",
    "reconciliation_receipts",
    "release_commit",
    "research_summary",
    "reviewer_authority",
    "scenario",
    "scope",
    "simulated_execution",
    "snapshot",
    "source_commit",
    "strategy_qualification",
    "synthetic_provider",
    "technical_indicators",
    "tested_commit",
    "walk_forward",
}
PROVIDER_FIELDS = {
    "display_authorized",
    "import_binding_sha256",
    "qualification_receipt_sha256",
}
PROVENANCE_FIELDS = {
    "data_classification",
    "database_identity_sha256",
    "execution_authorized",
    "live_enabled",
    "synthetic_activity",
}
REFRESH_FIELDS = {"after_research", "before_research"}
EXECUTION_FIELDS = {"orders", "signals"}
SNAPSHOT_FIELDS = {
    "deployed_commit",
    "generated_at",
    "paper",
    "projections",
    "provenance",
    "research",
    "schema_version",
    "source",
}
RESEARCH_FIELDS = {"run_count"}
PAPER_FIELDS = {"environment_state", "job_runs", "recovery"}
JOB_RUN_FIELDS = {"claimed", "failed", "succeeded", "total"}
RECOVERY_FIELDS = {
    "claimed_with_effects",
    "claimed_without_effects",
    "claims_older_than_one_hour",
    "reconciliation_receipts",
}
PROJECTION_FIELDS = {
    "blocked_runs",
    "certified_chain",
    "certified_outcomes",
    "dataset_certification",
    "datasets",
    "decision_activity",
    "decisions",
    "execution_ledger",
    "experiments",
    "market_data",
    "paper_activity",
    "portfolio",
    "strategies",
    "strategy_catalog",
}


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
    canonical = (
        json.dumps(
            receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode()
        + b"\n"
    )
    _require(raw == canonical, f"{path.name}:NON_CANONICAL")
    return receipt, raw


def verify_receipt_payload(
    name: str, raw: str, *, source_commit: str, tested_commit: str
) -> dict[str, Any]:
    """Verify one canonical embedded scenario receipt without trusting its digest."""
    source_commit = _commit(source_commit, "SOURCE_COMMIT")
    tested_commit = _commit(tested_commit, "TESTED_COMMIT")
    _require(name in EXPECTED_RECEIPTS, "RECEIPT_NAME_INVALID")
    _require(type(raw) is str, f"{name}:ROOT_INVALID")
    path = Path(name)
    try:
        receipt = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ReceiptBundleError(f"{name}:JSON_INVALID") from exc
    _require(type(receipt) is dict, f"{name}:ROOT_INVALID")
    canonical = (
        json.dumps(
            receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        + "\n"
    )
    _require(raw == canonical, f"{name}:NON_CANONICAL")
    _verify_receipt(path, receipt, source_commit, tested_commit)
    return receipt


def _verify_snapshot_schema(path: Path, snapshot: object, reason: str) -> None:
    _require(
        type(snapshot) is dict and set(snapshot) in (SNAPSHOT_FIELDS, SNAPSHOT_FIELDS | {"regime_research"}),
        f"{path.name}:{reason}_SNAPSHOT_SCHEMA_INVALID",
    )
    if "regime_research" in snapshot:
        from hope.api.dashboard_regimes import verified_synthetic_regimes

        _require(snapshot.get("provenance", {}).get("data_classification") == "DISPOSABLE_LAB",
                 f"{path.name}:{reason}_REGIME_PROVENANCE_INVALID")
        generated = datetime.fromisoformat(snapshot["generated_at"])
        verified_synthetic_regimes(snapshot["regime_research"], generated=generated, observed_at=generated)
    research = snapshot.get("research")
    paper = snapshot.get("paper")
    projections = snapshot.get("projections")
    _require(
        type(research) is dict and set(research) == RESEARCH_FIELDS,
        f"{path.name}:{reason}_RESEARCH_SCHEMA_INVALID",
    )
    _require(
        type(paper) is dict and set(paper) == PAPER_FIELDS,
        f"{path.name}:{reason}_PAPER_SCHEMA_INVALID",
    )
    _require(
        type(paper.get("job_runs")) is dict
        and set(paper["job_runs"]) == JOB_RUN_FIELDS,
        f"{path.name}:{reason}_JOB_RUN_SCHEMA_INVALID",
    )
    _require(
        type(paper.get("recovery")) is dict
        and set(paper["recovery"]) == RECOVERY_FIELDS,
        f"{path.name}:{reason}_RECOVERY_SCHEMA_INVALID",
    )
    _require(
        type(projections) is dict and set(projections) == PROJECTION_FIELDS,
        f"{path.name}:{reason}_PROJECTION_SCHEMA_INVALID",
    )


def _verify_scenario_projection(
    path: Path,
    *,
    scenario: str,
    market: str,
    snapshot: dict[str, Any],
    expected_fills: int,
) -> None:
    """Bind the labelled synthetic scenario to what PostgreSQL actually projected."""
    projections = snapshot.get("projections")
    _require(type(projections) is dict, f"{path.name}:PROJECTIONS_INVALID")

    outcomes = projections.get("certified_outcomes")
    expected_outcomes = {name: int(name == scenario) for name in SCENARIOS}
    _require(
        type(outcomes) is dict
        and outcomes.get("status") == "AVAILABLE"
        and outcomes.get("total") == 1
        and outcomes.get("claimed_records") == 0
        and outcomes.get("by_outcome") == expected_outcomes,
        f"{path.name}:SCENARIO_OUTCOME_CONTRADICTION",
    )
    _instant(
        outcomes.get("latest_decision_at"),
        f"{path.name}:SCENARIO_DECISION_TIME_INVALID",
    )
    expected_reasons = {name: 0 for name in RISK_REASONS}
    if scenario == "RISK_BLOCKED":
        expected_reasons["MAX_POSITION_NOTIONAL_EXCEEDED"] = 1
    _require(
        outcomes.get("risk_blocked_reasons") == expected_reasons,
        f"{path.name}:RISK_REASON_CONTRADICTION",
    )

    activity = projections.get("decision_activity")
    expected_no_trade = int(scenario != "FILLED")
    _require(
        type(activity) is dict
        and activity.get("status") == "AVAILABLE"
        and activity.get("claimed_no_trade") == 0
        and activity.get("no_trade_records") == expected_no_trade,
        f"{path.name}:DECISION_ACTIVITY_CONTRADICTION",
    )
    if expected_no_trade:
        _instant(
            activity.get("latest_decision_at"),
            f"{path.name}:DECISION_ACTIVITY_TIME_INVALID",
        )
    else:
        _require(
            activity.get("latest_decision_at") is None,
            f"{path.name}:DECISION_ACTIVITY_CONTRADICTION",
        )

    paper_activity = projections.get("paper_activity")
    _require(
        type(paper_activity) is dict
        and paper_activity.get("status") == "AVAILABLE"
        and paper_activity.get("succeeded_no_trade") == expected_no_trade,
        f"{path.name}:PAPER_ACTIVITY_CONTRADICTION",
    )
    _instant(
        paper_activity.get("last_completed_at"),
        f"{path.name}:PAPER_ACTIVITY_TIME_INVALID",
    )

    paper = snapshot.get("paper")
    _require(
        type(paper) is dict
        and paper.get("environment_state") == "RUNNING"
        and paper.get("job_runs")
        == {"claimed": 0, "failed": 0, "succeeded": 1, "total": 1}
        and paper.get("recovery")
        == {
            "claimed_with_effects": 0,
            "claimed_without_effects": 0,
            "claims_older_than_one_hour": 0,
            "reconciliation_receipts": 1,
        },
        f"{path.name}:ISOLATED_PAPER_OBSERVATION_CONTRADICTION",
    )

    catalog = projections.get("strategy_catalog")
    rows = catalog.get("rows") if type(catalog) is dict else None
    _require(
        type(catalog) is dict
        and catalog.get("status") == "AVAILABLE"
        and catalog.get("total") == 1
        and catalog.get("truncated") is False
        and type(rows) is list
        and len(rows) == 1
        and rows[0].get("candidate_state") == "OPERATIONAL_CANDIDATE"
        and rows[0].get("family_code") == "TIME_SERIES_TREND"
        and rows[0].get("markets") == [market],
        f"{path.name}:STRATEGY_MARKET_CONTRADICTION",
    )

    ledger = projections.get("execution_ledger")
    expected_market_fills = {"INDIA": 0, "OTHER": 0, "USA": 0}
    expected_market_fills[market] = expected_fills
    _require(
        type(ledger) is dict
        and ledger.get("fills_by_market") == expected_market_fills
        and ledger.get("unapplied_fills_by_market")
        == {"INDIA": 0, "OTHER": 0, "USA": 0}
        and ledger.get("reconciliation_state")
        == ("OBSERVED_COMPLETE" if expected_fills else "NO_FILLS"),
        f"{path.name}:LEDGER_MARKET_CONTRADICTION",
    )


def _verify_receipt(
    path: Path, receipt: dict[str, Any], source_commit: str, tested_commit: str
) -> None:
    _require(set(receipt) == RECEIPT_FIELDS, f"{path.name}:RECEIPT_SCHEMA_INVALID")
    parts = path.stem.split("_")
    _require(len(parts) >= 4, f"{path.name}:NAME_INVALID")
    market = parts[2]
    scenario = "_".join(parts[3:])
    _require(market in MARKETS, f"{path.name}:MARKET_INVALID")
    _require(scenario in SCENARIOS, f"{path.name}:SCENARIO_INVALID")
    _require(receipt.get("market") == market, f"{path.name}:MARKET_MISMATCH")
    _require(receipt.get("scenario") == scenario, f"{path.name}:SCENARIO_MISMATCH")
    _require(
        receipt.get("currency") == MARKETS[market], f"{path.name}:CURRENCY_MISMATCH"
    )

    for field in ("release_commit", "source_commit"):
        _require(
            receipt.get(field) == source_commit, f"{path.name}:{field.upper()}_MISMATCH"
        )
    _require(
        receipt.get("tested_commit") == tested_commit,
        f"{path.name}:TESTED_COMMIT_MISMATCH",
    )
    snapshot = receipt.get("snapshot")
    _verify_snapshot_schema(path, snapshot, "ROOT")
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
        set(provenance) == PROVENANCE_FIELDS,
        f"{path.name}:PROVENANCE_SCHEMA_INVALID",
    )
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
    _require(
        indicators.get("input_count") == 40, f"{path.name}:INDICATOR_COUNT_INVALID"
    )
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
            _decimal(indicators.get(field), f"{path.name}:{field.upper()}_INVALID")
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
    _require(set(provider) == PROVIDER_FIELDS, f"{path.name}:PROVIDER_SCHEMA_INVALID")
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
    _require(
        set(execution) == EXECUTION_FIELDS,
        f"{path.name}:EXECUTION_SCHEMA_INVALID",
    )
    signals = execution.get("signals")
    orders = execution.get("orders")
    _require(
        type(signals) is list
        and type(orders) is list
        and len(signals) == expected
        and len(orders) == expected,
        f"{path.name}:EXECUTION_EVIDENCE_INVALID",
    )
    if expected:
        signal = signals[0]
        order = orders[0]
        _require(
            type(signal) is dict
            and signal.get("state") == "SIGNAL"
            and type(order) is dict
            and order.get("side") == "BUY"
            and order.get("quantity") == "2"
            and order.get("filled_quantity") == "2"
            and _decimal(order.get("fill_price"), f"{path.name}:FILL_PRICE_INVALID")
            == Decimal("100.02")
            and _decimal(
                order.get("transaction_cost"),
                f"{path.name}:TRANSACTION_COST_INVALID",
            )
            == Decimal("0.20004")
            and _instant(
                signal.get("decision_time"),
                f"{path.name}:SIGNAL_TIME_INVALID",
            )
            <= _instant(
                order.get("filled_at"),
                f"{path.name}:FILL_TIME_INVALID",
            ),
            f"{path.name}:EXECUTION_SCENARIO_CONTRADICTION",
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
    _verify_scenario_projection(
        path,
        scenario=scenario,
        market=market,
        snapshot=snapshot,
        expected_fills=expected,
    )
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
    _require(set(refresh) == REFRESH_FIELDS, f"{path.name}:REFRESH_SCHEMA_INVALID")
    before = refresh.get("before_research")
    after = refresh.get("after_research")
    _require(
        type(before) is dict and type(after) is dict, f"{path.name}:REFRESH_INVALID"
    )
    for observed in (before, after):
        _verify_snapshot_schema(path, observed, "REFRESH")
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
            set(observed_provenance) == PROVENANCE_FIELDS,
            f"{path.name}:PROVENANCE_SCHEMA_INVALID",
        )
        _require(
            observed.get("schema_version") == snapshot.get("schema_version")
            and observed.get("source") == snapshot.get("source"),
            f"{path.name}:REFRESH_SCHEMA_MISMATCH",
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
        after.get("paper") == snapshot.get("paper")
        and after.get("projections") == snapshot.get("projections")
        and after.get("regime_research") == snapshot.get("regime_research"),
        f"{path.name}:REFRESH_GENERATION_CONTRADICTION",
    )
    before_projections = before.get("projections")
    _require(
        type(before_projections) is dict
        and before_projections.get("market_data", {}).get("bar_count") == 0
        and before_projections.get("execution_ledger", {}).get("fills") == 0
        and before_projections.get("certified_outcomes", {}).get("total") == 0,
        f"{path.name}:REFRESH_BASELINE_CONTRADICTION",
    )
    snapshot_generation = _instant(
        snapshot.get("generated_at"), f"{path.name}:SNAPSHOT_TIME_INVALID"
    )
    _require(
        _instant(before.get("generated_at"), f"{path.name}:REFRESH_TIME_INVALID")
        < snapshot_generation
        <= _instant(after.get("generated_at"), f"{path.name}:REFRESH_TIME_INVALID"),
        f"{path.name}:REFRESH_TIME_INVALID",
    )


def _verify_receipt_inventory(directory: Path) -> None:
    allowed = EXPECTED_RECEIPTS | {MANIFEST_NAME}
    with os.scandir(directory) as entries:
        names = [entry.name for entry in islice(entries, len(allowed) + 1)]
    observed = set(names)
    _require(
        len(names) in {len(EXPECTED_RECEIPTS), len(allowed)}
        and (observed == EXPECTED_RECEIPTS or observed == allowed),
        "RECEIPT_SET_MISMATCH",
    )


def _read_receipt(path: Path) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(MAX_RECEIPT_BYTES + 1)
    _require(len(raw) <= MAX_RECEIPT_BYTES, f"{path.name}:RECEIPT_TOO_LARGE")
    return raw


def verify_and_manifest(
    directory: Path, *, source_commit: str, tested_commit: str
) -> dict[str, Any]:
    """Verify the exact six-receipt set and atomically publish its digest manifest."""
    source_commit = _commit(source_commit, "SOURCE_COMMIT")
    tested_commit = _commit(tested_commit, "TESTED_COMMIT")
    _verify_receipt_inventory(directory)
    snapshots: dict[str, bytes] = {}
    digests: dict[str, str] = {}
    for name in sorted(EXPECTED_RECEIPTS):
        raw = _read_receipt(directory / name)
        snapshots[name] = raw
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ReceiptBundleError(f"{name}:JSON_INVALID") from exc
        verify_receipt_payload(
            name,
            decoded,
            source_commit=source_commit,
            tested_commit=tested_commit,
        )
        digests[name] = hashlib.sha256(raw).hexdigest()

    _verify_receipt_inventory(directory)
    for name, snapshot in snapshots.items():
        _require(
            _read_receipt(directory / name) == snapshot,
            f"{name}:RECEIPT_CHANGED_DURING_VALIDATION",
        )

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
    payload = (
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    )
    temporary = directory / ".SYNTHETIC_LAB_MANIFEST.json.tmp"
    target = directory / MANIFEST_NAME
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
