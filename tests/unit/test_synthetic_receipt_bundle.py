import copy
import json
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import synthetic_receipt_bundle as receipt_bundle
from synthetic_receipt_bundle import (
    EXPECTED_RECEIPTS,
    ReceiptBundleError,
    verify_and_manifest,
)

SOURCE = "1" * 40
TESTED = "2" * 40


def _receipt(
    market: str,
    scenario: str,
    *,
    source_commit: str = SOURCE,
    tested_commit: str = TESTED,
) -> dict:
    filled = scenario == "FILLED"
    count = int(filled)
    decision_count = int(scenario != "NO_TRADE")
    currency = "INR" if market == "INDIA" else "USD"
    portfolio = (
        {
            "status": "AVAILABLE",
            "currency": currency,
            "cash": "799.75996",
            "equity": "999.75996",
            "commissions": "0.20004",
            "pnl": "-0.24004",
            "positions": {"instrument": "2"},
        }
        if filled
        else {"status": "UNAVAILABLE"}
    )
    database_identity = "a" * 64
    provenance = {
        "data_classification": "DISPOSABLE_LAB",
        "database_identity_sha256": database_identity,
        "synthetic_activity": True,
        "execution_authorized": False,
        "live_enabled": False,
    }
    research = {"run_count": 2}
    outcomes = {
        name: int(name == scenario) for name in ("FILLED", "NO_TRADE", "RISK_BLOCKED")
    }
    risk_reasons = {
        name: 0
        for name in (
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
        )
    }
    if scenario == "RISK_BLOCKED":
        risk_reasons["MAX_POSITION_NOTIONAL_EXCEEDED"] = 1
    market_fills = {"INDIA": 0, "OTHER": 0, "USA": 0}
    market_fills[market] = count
    no_trade = int(not filled)
    ledger = {
        "status": "AVAILABLE",
        "fills": count,
        "applied_fills": count,
        "fill_applications": count,
        "accounting_receipts": count,
        "fills_without_application": 0,
        "applications_without_pnl": 0,
        "fills_by_market": market_fills,
        "unapplied_fills_by_market": {"INDIA": 0, "OTHER": 0, "USA": 0},
        "reconciliation_state": "OBSERVED_COMPLETE" if filled else "NO_FILLS",
    }
    projections = {
        "blocked_runs": {"status": "AVAILABLE", "total": 0},
        "certified_chain": {"status": "AVAILABLE"},
        "dataset_certification": {"status": "AVAILABLE"},
        "datasets": {"status": "AVAILABLE"},
        "decisions": {"status": "AVAILABLE", "total": 1},
        "experiments": {"status": "AVAILABLE", "total": 2},
        "portfolio": {"status": "UNAVAILABLE"},
        "strategies": {"status": "AVAILABLE", "versions": 1},
        "market_data": {
            "status": "AVAILABLE",
            "bar_count": 41,
            "latest_event_at": "2025-01-01T10:02:00+00:00",
        },
        "execution_ledger": ledger,
        "certified_outcomes": {
            "status": "AVAILABLE",
            "total": 1,
            "claimed_records": 0,
            "latest_decision_at": "2025-01-01T10:00:00+00:00",
            "by_outcome": outcomes,
            "risk_blocked_reasons": risk_reasons,
        },
        "decision_activity": {
            "status": "AVAILABLE",
            "claimed_no_trade": 0,
            "no_trade_records": no_trade,
            "latest_decision_at": ("2025-01-01T10:00:00+00:00" if no_trade else None),
        },
        "paper_activity": {
            "status": "AVAILABLE",
            "succeeded_no_trade": no_trade,
            "last_completed_at": "2025-01-01T10:01:00+00:00",
        },
        "strategy_catalog": {
            "status": "AVAILABLE",
            "total": 1,
            "truncated": False,
            "rows": [
                {
                    "candidate_state": "OPERATIONAL_CANDIDATE",
                    "family_code": "TIME_SERIES_TREND",
                    "markets": [market],
                }
            ],
        },
    }
    baseline_projections = copy.deepcopy(projections)
    baseline_projections["market_data"]["bar_count"] = 0
    baseline_projections["execution_ledger"]["fills"] = 0
    baseline_projections["certified_outcomes"]["total"] = 0
    paper = {
        "environment_state": "RUNNING",
        "job_runs": {"claimed": 0, "failed": 0, "succeeded": 1, "total": 1},
        "recovery": {
            "claimed_with_effects": 0,
            "claimed_without_effects": 0,
            "claims_older_than_one_hour": 0,
            "reconciliation_receipts": 1,
        },
    }
    return {
        "scope": "SYNTHETIC_LAB",
        "operational_paper": False,
        "live_enabled": False,
        "independent_production_admission": False,
        "release_commit": source_commit,
        "source_commit": source_commit,
        "tested_commit": tested_commit,
        "market": market,
        "currency": currency,
        "scenario": scenario,
        "persisted_bars": 41,
        "pit_bars": 40,
        "reconciliation_receipts": 1,
        "max_volume_participation": "0.1",
        "manifest_sha256": "e" * 64,
        "cost_assumptions": "0.1% commission and 2bps slippage; synthetic fixture",
        "inputs_sha256": "b" * 64,
        "technical_indicators": {
            "instrument_id": "33333333-4444-4444-8888-444444444444",
            "event_time": "2025-01-01T10:00:00+00:00",
            "available_time": "2025-01-01T10:00:00+00:00",
            "close": "100",
            "ema": "100.000",
            "rsi": "50",
            "macd": "0E-31",
            "macd_signal": "0E-37",
            "macd_histogram": "0",
            "atr": "2",
            "momentum_return": "0",
            "input_count": 40,
            "inputs_sha256": "b" * 64,
        },
        "synthetic_provider": {
            "display_authorized": True,
            "qualification_receipt_sha256": "c" * 64,
            "import_binding_sha256": "d" * 64,
        },
        "research_summary": {
            "decisions": decision_count,
            "fills": count,
            "total_return": "-0.00024004" if filled else "0",
        },
        "simulated_execution": {
            "signals": [
                {"state": "SIGNAL", "decision_time": "2025-01-01T10:00:00+00:00"}
            ]
            * count,
            "orders": [
                {
                    "side": "BUY",
                    "quantity": "2",
                    "filled_quantity": "2",
                    "fill_price": "100.02",
                    "transaction_cost": "0.20004",
                    "filled_at": "2025-01-01T10:01:00+00:00",
                }
            ]
            * count,
        },
        "reviewer_authority": "EXPLICIT_TEST_MODEL",
        "other_stage_scope": "EXPLICIT_TEST_REVIEW_MODEL_NOT_STAGE_QUALIFICATION",
        "strategy_qualification": "NOT_QUALIFIED; synthetic smoke hypothesis only",
        "walk_forward": [
            {
                "train_end": f"2025-01-01T10:0{index * 3}:00+00:00",
                "test_start": f"2025-01-01T10:0{index * 3 + 1}:00+00:00",
                "test_end": f"2025-01-01T10:0{index * 3 + 2}:00+00:00",
                "fill_count": count,
                "total_return": "-0.00024004" if filled else "0",
            }
            for index in range(2)
        ],
        "portfolio": portfolio,
        "dashboard_refresh": {
            "before_research": {
                "schema_version": 2,
                "source": "hope_postgresql",
                "deployed_commit": source_commit,
                "generated_at": "2026-12-01T07:00:00+00:00",
                "provenance": provenance,
                "research": {"run_count": 0},
                "paper": copy.deepcopy(paper),
                "projections": baseline_projections,
            },
            "after_research": {
                "schema_version": 2,
                "source": "hope_postgresql",
                "deployed_commit": source_commit,
                "generated_at": "2026-12-01T08:00:00+00:00",
                "provenance": provenance,
                "research": research,
                "paper": copy.deepcopy(paper),
                "projections": copy.deepcopy(projections),
            },
        },
        "snapshot": {
            "schema_version": 2,
            "source": "hope_postgresql",
            "deployed_commit": source_commit,
            "generated_at": "2026-12-01T08:00:00+00:00",
            "provenance": provenance,
            "research": research,
            "paper": copy.deepcopy(paper),
            "projections": copy.deepcopy(projections),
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


def test_verifier_bounds_oversized_receipt_inventory(tmp_path, monkeypatch):
    inspected = 0

    def entries():
        nonlocal inspected
        for index in range(1_000):
            inspected += 1
            yield SimpleNamespace(name=f"unexpected-{index}.json")

    monkeypatch.setattr(os, "scandir", lambda _path: nullcontext(entries()))
    with pytest.raises(ReceiptBundleError, match="RECEIPT_SET_MISMATCH"):
        receipt_bundle._verify_receipt_inventory(tmp_path)
    assert inspected == len(EXPECTED_RECEIPTS) + 2


def test_verifier_rejects_receipt_changed_during_validation(
    tmp_path, monkeypatch,
):
    _bundle(tmp_path)
    verify_payload = receipt_bundle.verify_receipt_payload
    changed = None

    def mutate_after_verification(name, decoded, **kwargs):
        nonlocal changed
        verify_payload(name, decoded, **kwargs)
        if changed is None:
            changed = name
            path = tmp_path / name
            path.write_bytes(path.read_bytes() + b" ")

    monkeypatch.setattr(
        receipt_bundle, "verify_receipt_payload", mutate_after_verification,
    )
    with pytest.raises(
        ReceiptBundleError, match="RECEIPT_CHANGED_DURING_VALIDATION",
    ):
        verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)
    assert changed is not None


def test_verifier_rejects_oversized_receipt(tmp_path):
    _bundle(tmp_path)
    target = tmp_path / "SYNTHETIC_LAB_INDIA_FILLED.json"
    target.write_bytes(b"x" * (receipt_bundle.MAX_RECEIPT_BYTES + 1))
    with pytest.raises(ReceiptBundleError, match="RECEIPT_TOO_LARGE"):
        verify_and_manifest(tmp_path, source_commit=SOURCE, tested_commit=TESTED)


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (lambda value: value.update(live_enabled=True), "LIVE_UNSAFE"),
        (
            lambda value: value.update(deployment_authorized=True),
            "RECEIPT_SCHEMA_INVALID",
        ),
        (
            lambda value: value["synthetic_provider"].update(credentials_hint="x"),
            "PROVIDER_SCHEMA_INVALID",
        ),
        (
            lambda value: value["snapshot"]["provenance"].update(
                operational_paper=True
            ),
            "PROVENANCE_SCHEMA_INVALID",
        ),
        (
            lambda value: value["dashboard_refresh"].update(authorized=True),
            "REFRESH_SCHEMA_INVALID",
        ),
        (
            lambda value: value["simulated_execution"].update(live_order_id="x"),
            "EXECUTION_SCHEMA_INVALID",
        ),
        (
            lambda value: value["snapshot"].update(operational_paper=True),
            "ROOT_SNAPSHOT_SCHEMA_INVALID",
        ),
        (
            lambda value: value["snapshot"]["paper"].update(activation=True),
            "ROOT_PAPER_SCHEMA_INVALID",
        ),
        (
            lambda value: value["snapshot"]["projections"].update(
                release_authorized=True
            ),
            "ROOT_PROJECTION_SCHEMA_INVALID",
        ),
        (
            lambda value: value["dashboard_refresh"]["before_research"].update(
                deployment_authorized=True
            ),
            "REFRESH_SNAPSHOT_SCHEMA_INVALID",
        ),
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
        (
            lambda value: value["technical_indicators"].update(rsi="51"),
            "RSI_CONTRADICTION",
        ),
        (
            lambda value: value["synthetic_provider"].update(display_authorized=False),
            "DISPLAY_AUTHORIZATION_MISSING",
        ),
        (
            lambda value: value["research_summary"].update(fills=2),
            "RESEARCH_FILL_INVALID",
        ),
        (
            lambda value: value["dashboard_refresh"]["after_research"][
                "research"
            ].update(run_count=1),
            "REFRESH_COUNT_MISMATCH",
        ),
        (
            lambda value: value["snapshot"]["projections"]["certified_outcomes"][
                "by_outcome"
            ].update(FILLED=0, NO_TRADE=1),
            "SCENARIO_OUTCOME_CONTRADICTION",
        ),
        (
            lambda value: value["snapshot"]["projections"]["certified_outcomes"][
                "risk_blocked_reasons"
            ].update(MAX_POSITION_NOTIONAL_EXCEEDED=1),
            "RISK_REASON_CONTRADICTION",
        ),
        (
            lambda value: value["snapshot"]["projections"]["strategy_catalog"]["rows"][
                0
            ].update(markets=["USA"]),
            "STRATEGY_MARKET_CONTRADICTION",
        ),
        (
            lambda value: value["snapshot"]["projections"]["execution_ledger"][
                "fills_by_market"
            ].update(INDIA=0, OTHER=1),
            "LEDGER_MARKET_CONTRADICTION",
        ),
        (
            lambda value: value["simulated_execution"]["orders"][0].update(
                quantity="3"
            ),
            "EXECUTION_SCENARIO_CONTRADICTION",
        ),
        (
            lambda value: value["dashboard_refresh"]["after_research"]["projections"][
                "market_data"
            ].update(bar_count=40),
            "REFRESH_GENERATION_CONTRADICTION",
        ),
        (
            lambda value: value["dashboard_refresh"]["before_research"]["projections"][
                "certified_outcomes"
            ].update(total=1),
            "REFRESH_BASELINE_CONTRADICTION",
        ),
        (
            lambda value: value["dashboard_refresh"]["after_research"].update(
                schema_version=1
            ),
            "REFRESH_SCHEMA_MISMATCH",
        ),
        (
            lambda value: value["portfolio"]["positions"].update(instrument="3"),
            "PORTFOLIO_POSITION_INVALID",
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
        verify_and_manifest(
            tmp_path, source_commit="not-a-commit", tested_commit=TESTED
        )
