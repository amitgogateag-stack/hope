from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hope.api.served_runtime_qualification import verify


SOURCE = "a" * 40
TESTED = "b" * 40


def _write(path: Path, value: object) -> bytes:
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    path.write_bytes(raw)
    return raw


def _bundle(path: Path) -> dict[str, object]:
    path.mkdir(mode=0o755)
    evidence = {
        "receipts": {"india.json": {}, "usa.json": {}},
        "regime_evidence": {"INDIA": {}, "USA": {}},
        "holdout_evidence": {
            market: {name: {} for name in (
                "BREAKOUT", "DEFENSIVE_RELATIVE_STRENGTH",
                "RELATIVE_STRENGTH_RECOVERY", "RSI2_REVERSAL",
            )}
            for market in ("INDIA", "USA")
        },
        "ranking_evidence": {
            market: {name: {} for name in (
                "BEAR_TREND", "BULL_TREND", "RECOVERY", "SIDEWAYS",
            )}
            for market in ("INDIA", "USA")
        },
    }
    evidence_raw = _write(path / "evidence.json", evidence)
    metrics_raw = _write(path / "metrics.json", {
        "cases": {"india.json": {}, "usa.json": {}},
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
        "scenario_receipts": 2,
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
    "evidence", "missing_metrics", "paper", "inventory", "identity", "matrix", "extra_file",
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
        raw = _write(directory / "evidence.json", evidence)
        summary["evidence_sha256"] = hashlib.sha256(raw).hexdigest()
        metrics = json.loads((directory / "metrics.json").read_bytes())
        metrics["evidence_sha256"] = summary["evidence_sha256"]
        metrics_raw = _write(directory / "metrics.json", metrics)
        summary["metrics_sha256"] = hashlib.sha256(metrics_raw).hexdigest()
        summary["ranking_publications"] = 7
        _write(directory / "qualification.json", summary)
    else:
        _write(directory / "unexpected.json", {})
    with pytest.raises(ValueError):
        verify(
            directory,
            source_commit=SOURCE,
            tested_commit=TESTED,
            postgres_major=16,
        )
