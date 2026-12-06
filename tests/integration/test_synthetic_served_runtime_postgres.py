"""Run the served synthetic research producer chain against disposable PostgreSQL."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/synthetic_research"
sys.path.insert(0, str(DEPLOY))

import runtime  # noqa: E402
from qualification import assert_complete_research_evidence  # noqa: E402


def _inventory(engine) -> tuple[tuple[object, ...], ...]:
    with engine.connect() as connection:
        return tuple(tuple(row) for row in connection.exec_driver_sql(
            "SELECT datname, oid, pg_get_userbyid(datdba) "
            "FROM pg_database WHERE NOT datistemplate ORDER BY datname"
        ))


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("HOPE_SERVED_RUNTIME_ACCEPTANCE") != "1",
    reason="explicit served-runtime qualification required",
)
def test_served_runtime_publishes_complete_research_evidence(
    postgres_engine, tmp_path: Path, monkeypatch,
) -> None:
    source = os.environ["HOPE_SOURCE_COMMIT"].lower()
    tested = os.environ["HOPE_TESTED_COMMIT"].lower()
    postgres = os.environ["HOPE_TEST_POSTGRES_MAJOR"]
    assert re.fullmatch(r"[a-f0-9]{40}", source)
    assert re.fullmatch(r"[a-f0-9]{40}", tested)
    assert postgres in {"16", "17"}
    assert postgres_engine.url.host in {"localhost", "127.0.0.1", "postgres"}

    monkeypatch.setattr(runtime, "SOURCE", source)
    monkeypatch.setattr(runtime, "TESTED", tested)
    state = tmp_path / "state"
    scratch = tmp_path / "research"
    state.mkdir()
    scratch.mkdir()
    before = _inventory(postgres_engine)
    lock_path = tmp_path / "writer.lock"
    lock_path.touch(mode=0o600)
    with lock_path.open("rb") as lock:
        evidence, observed_postgres, metrics = runtime.run_research(
            SimpleNamespace(repo=ROOT, state=state),
            scratch,
            postgres_engine.url.render_as_string(hide_password=False),
            postgres,
            lock.fileno(),
            reservation_path=None,
            qualification=True,
        )

    assert observed_postgres == postgres
    assert _inventory(postgres_engine) == before
    assert not (state / ".database-reservation.json").exists()
    assert_complete_research_evidence({"evidence": evidence})
    parsed = json.loads(evidence)
    parsed_metrics = json.loads(metrics)
    evidence_sha256 = hashlib.sha256(evidence.encode()).hexdigest()
    assert parsed_metrics["evidence_sha256"] == evidence_sha256
    assert set(parsed_metrics["cases"]) == set(parsed["receipts"])

    output = Path(os.environ["HOPE_SYNTHETIC_RUNTIME_QUALIFICATION_DIR"])
    output.mkdir(parents=True, exist_ok=False)
    (output / "evidence.json").write_text(evidence, encoding="utf-8")
    (output / "metrics.json").write_text(metrics, encoding="utf-8")
    inventory_before_bytes = (
        json.dumps(before, separators=(",", ":")) + "\n"
    ).encode()
    inventory_after = _inventory(postgres_engine)
    inventory_after_bytes = (
        json.dumps(inventory_after, separators=(",", ":")) + "\n"
    ).encode()
    assert inventory_after == before
    (output / "database-inventory-before.json").write_bytes(
        inventory_before_bytes
    )
    (output / "database-inventory-after.json").write_bytes(
        inventory_after_bytes
    )
    summary = {
        "schema": "hope.synthetic-served-runtime-qualification.v2",
        "source_commit": source,
        "tested_commit": tested,
        "postgres_major": int(postgres),
        "evidence_sha256": evidence_sha256,
        "metrics_sha256": hashlib.sha256(metrics.encode()).hexdigest(),
        "database_inventory_before_sha256": hashlib.sha256(
            inventory_before_bytes
        ).hexdigest(),
        "database_inventory_after_sha256": hashlib.sha256(
            inventory_after_bytes
        ).hexdigest(),
        "database_inventory_unchanged": True,
        "scenario_receipts": len(parsed["receipts"]),
        "regime_markets": len(parsed["regime_evidence"]),
        "holdout_studies": sum(len(value) for value in parsed["holdout_evidence"].values()),
        "ranking_publications": sum(len(value) for value in parsed["ranking_evidence"].values()),
        "admission_authority": False,
        "operational_paper": False,
        "live_enabled": False,
    }
    (output / "qualification.json").write_text(
        json.dumps(summary, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
