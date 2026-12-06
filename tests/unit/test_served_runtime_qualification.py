from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hope.api.served_runtime_qualification import (
    HYPOTHESES,
    MARKETS,
    REGIMES,
    SCENARIOS,
    verify,
)


SOURCE = "a" * 40
TESTED = "b" * 40


def _write(path: Path, value: object) -> bytes:
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    path.write_bytes(raw)
    return raw


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _rebind_evidence(
    directory: Path, summary: dict[str, object], evidence: dict[str, object],
) -> None:
    raw = _write(directory / "evidence.json", evidence)
    summary["evidence_sha256"] = hashlib.sha256(raw).hexdigest()
    metrics = json.loads((directory / "metrics.json").read_bytes())
    metrics["evidence_sha256"] = summary["evidence_sha256"]
    metrics_raw = _write(directory / "metrics.json", metrics)
    summary["metrics_sha256"] = hashlib.sha256(metrics_raw).hexdigest()
    _write(directory / "qualification.json", summary)


def _bundle(path: Path) -> dict[str, object]:
    path.mkdir(mode=0o755)
    receipts: dict[str, str] = {}
    receipt_hashes: dict[str, str] = {}
    for name, (market, scenario) in sorted(SCENARIOS.items()):
        receipt = _canonical({
            "independent_production_admission": False,
            "live_enabled": False,
            "market": market,
            "operational_paper": False,
            "scenario": scenario,
            "scope": "SYNTHETIC_LAB",
            "source_commit": SOURCE,
            "tested_commit": TESTED,
        })
        receipts[name] = receipt
        receipt_hashes[name] = hashlib.sha256(receipt.encode()).hexdigest()
    manifest = _canonical({
        "independent_production_admission": False,
        "live_enabled": False,
        "operational_paper": False,
        "receipts": receipt_hashes,
        "schema_version": 1,
        "scope": "SYNTHETIC_LAB_RECEIPT_BUNDLE",
        "source_commit": SOURCE,
        "tested_commit": TESTED,
    })
    regime_evidence: dict[str, dict[str, object]] = {}
    holdout_evidence: dict[str, dict[str, dict[str, object]]] = {}
    ranking_evidence: dict[str, dict[str, dict[str, object]]] = {}
    for market in MARKETS:
        regime_receipt = _canonical({
            "market": market,
            "postgres_major": 16,
            "schema": "hope.synthetic-regime-receipt.v1",
            "source_commit": SOURCE,
            "tested_commit": TESTED,
        })
        regime_evidence[market] = {
            "receipt": regime_receipt,
            "sha256": hashlib.sha256(regime_receipt.encode()).hexdigest(),
        }
        holdout_evidence[market] = {}
        for hypothesis in HYPOTHESES:
            holdout = _canonical({
                "hypothesis": hypothesis,
                "market": market,
                "schema": "hope.research.synthetic-hypothesis-evidence.v1",
            })
            holdout_evidence[market][hypothesis] = {
                "evidence": holdout,
                "sha256": hashlib.sha256(holdout.encode()).hexdigest(),
                "source_commit": SOURCE,
                "tested_commit": TESTED,
            }
        ranking_evidence[market] = {}
        for regime in REGIMES:
            policy = _canonical({"market": market, "regime": regime})
            policy_sha = hashlib.sha256(policy.encode()).hexdigest()
            result = _canonical({
                "market": market,
                "policy_sha256": policy_sha,
                "regime": regime,
                "research_only": True,
            })
            ranking = _canonical({
                "policy": policy,
                "policy_sha256": policy_sha,
                "research_only": True,
                "result": result,
                "result_sha256": hashlib.sha256(result.encode()).hexdigest(),
                "schema": "hope.research.regime-ranking-receipt.v1",
                "source_commit": SOURCE,
                "tested_commit": TESTED,
            })
            ranking_evidence[market][regime] = {
                "receipt": ranking,
                "sha256": hashlib.sha256(ranking.encode()).hexdigest(),
            }
    evidence = {
        "schema": "hope.synthetic-preview.v1",
        "manifest": manifest,
        "receipts": receipts,
        "regime_evidence": regime_evidence,
        "holdout_evidence": holdout_evidence,
        "ranking_evidence": ranking_evidence,
    }
    evidence_raw = _write(path / "evidence.json", evidence)
    metrics_raw = _write(path / "metrics.json", {
        "cases": {name: {} for name in SCENARIOS},
        "evidence_sha256": hashlib.sha256(evidence_raw).hexdigest(),
    })
    inventory_raw = _write(path / "database-inventory.json", [
        ["hope", 16384, "hope"], ["postgres", 5, "postgres"],
    ])
    summary: dict[str, object] = {
        "admission_authority": False,
        "database_inventory_sha256": hashlib.sha256(inventory_raw).hexdigest(),
        "database_inventory_unchanged": True,
        "evidence_sha256": hashlib.sha256(evidence_raw).hexdigest(),
        "holdout_studies": 8,
        "live_enabled": False,
        "metrics_sha256": hashlib.sha256(metrics_raw).hexdigest(),
        "operational_paper": False,
        "postgres_major": 16,
        "ranking_publications": 8,
        "regime_markets": 2,
        "scenario_receipts": 6,
        "schema": "hope.synthetic-served-runtime-qualification.v1",
        "source_commit": SOURCE,
        "tested_commit": TESTED,
    }
    _write(path / "qualification.json", summary)
    return summary


def test_verifies_complete_digest_bound_bundle(tmp_path: Path) -> None:
    expected = _bundle(tmp_path / "bundle")
    assert verify(
        tmp_path / "bundle",
        source_commit=SOURCE,
        tested_commit=TESTED,
        postgres_major=16,
    ) == expected


@pytest.mark.parametrize("fault", [
    "evidence", "missing_metrics", "paper", "inventory", "identity", "matrix",
    "nested_payload", "extra_file",
])
def test_rejects_incomplete_or_forged_bundle(tmp_path: Path, fault: str) -> None:
    directory = tmp_path / "bundle"
    summary = _bundle(directory)
    if fault == "evidence":
        (directory / "evidence.json").write_text("{}\n", encoding="utf-8")
    elif fault == "missing_metrics":
        (directory / "metrics.json").unlink()
    elif fault == "paper":
        summary["operational_paper"] = True
        _write(directory / "qualification.json", summary)
    elif fault == "inventory":
        rows = [["hope", 16384, "hope"], ["hope", 16385, "hope"]]
        raw = _write(directory / "database-inventory.json", rows)
        summary["database_inventory_sha256"] = hashlib.sha256(raw).hexdigest()
        _write(directory / "qualification.json", summary)
    elif fault == "identity":
        summary["source_commit"] = "c" * 40
        _write(directory / "qualification.json", summary)
    elif fault == "matrix":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        del evidence["ranking_evidence"]["USA"]["SIDEWAYS"]
        summary["ranking_publications"] = 7
        _rebind_evidence(directory, summary, evidence)
    elif fault == "nested_payload":
        evidence = json.loads((directory / "evidence.json").read_bytes())
        bound = evidence["holdout_evidence"]["INDIA"]["BREAKOUT"]
        bound["evidence"] = _canonical({
            "hypothesis": "BREAKOUT",
            "market": "USA",
            "schema": "hope.research.synthetic-hypothesis-evidence.v1",
        })
        bound["sha256"] = hashlib.sha256(bound["evidence"].encode()).hexdigest()
        _rebind_evidence(directory, summary, evidence)
    else:
        _write(directory / "unexpected.json", {})
    with pytest.raises(ValueError):
        verify(
            directory,
            source_commit=SOURCE,
            tested_commit=TESTED,
            postgres_major=16,
        )
