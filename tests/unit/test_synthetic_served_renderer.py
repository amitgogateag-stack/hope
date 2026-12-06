import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
DOCUMENT_CONTROLLER = "if(typeof document!=='undefined') {"


def test_served_renderer_is_the_verified_preview_core() -> None:
    preview_source = (ROOT / "docs/dashboard/synthetic.js").read_text(encoding="utf-8")
    verified_core, separator, _ = preview_source.partition(DOCUMENT_CONTROLLER)
    assert separator

    served_source = (
        ROOT / "deploy/synthetic_research/verified_renderer.js"
    ).read_text(encoding="utf-8")
    assert served_source == verified_core


def test_served_page_exposes_optional_research_evidence_sections() -> None:
    page = (ROOT / "deploy/synthetic_research/index.html").read_text(encoding="utf-8")
    for section_id in (
        "regime-research",
        "holdout-research",
        "ranking-readiness",
    ):
        assert page.count(f'id="{section_id}"') == 1


def test_runtime_publishes_all_verified_research_evidence() -> None:
    runtime = (
        ROOT / "deploy/synthetic_research/runtime.py"
    ).read_text(encoding="utf-8")
    for environment_variable in (
        "HOPE_SYNTHETIC_REGIME_RECEIPT_DIR",
        "HOPE_SYNTHETIC_HOLDOUT_RECEIPT_DIR",
        "HOPE_SYNTHETIC_RANKING_RECEIPT_DIR",
    ):
        assert runtime.count(environment_variable) == 1
    for producer in (
        "tests/integration/test_synthetic_research_chain_postgres.py",
        "tests/integration/test_certified_regime_postgres.py",
        "tests/unit/test_regime_hypotheses.py",
    ):
        assert runtime.count(producer) == 1
    for preview_option in (
        "--regime-directory",
        "--holdout-directory",
        "--ranking-directory",
        "--postgres-major",
    ):
        assert runtime.count(preview_option) == 1


@pytest.mark.parametrize("qualification", [False, True])
def test_runtime_binds_every_producer_to_the_atomic_preview(
    tmp_path: Path, monkeypatch, qualification: bool,
) -> None:
    runtime_path = ROOT / "deploy/synthetic_research/runtime.py"
    specification = importlib.util.spec_from_file_location(
        "synthetic_research_runtime_under_test", runtime_path
    )
    assert specification and specification.loader
    runtime = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(runtime)

    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if "pytest" in command:
            metrics = tmp_path / "metrics"
            metrics.mkdir()
            (metrics / "case.json").write_text(
                '{"canonical_result":{"large":"qualification-only"},"kept":1}\n',
                encoding="utf-8",
            )
        if "hope.api.synthetic_preview" in command:
            preview = tmp_path / "preview"
            preview.mkdir()
            (preview / "evidence.json").write_text(
                json.dumps({"receipts": {"case.json": "{}"}}) + "\n",
                encoding="utf-8",
            )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runtime.subprocess, "run", run)
    result = runtime.run_research(
        SimpleNamespace(repo=ROOT, state=tmp_path / "state"),
        tmp_path,
        "postgresql+psycopg://runner@/control",
        "17",
        42,
        reservation_path=tmp_path / "state/.database-reservation.json",
        qualification=qualification,
    )

    pytest_command, pytest_options = calls[0]
    assert pytest_options["pass_fds"] == (42,)
    assert pytest_options["timeout"] == 210
    assert pytest_command[-3:] == [
        "tests/integration/test_synthetic_research_chain_postgres.py",
        "tests/integration/test_certified_regime_postgres.py",
        "tests/unit/test_regime_hypotheses.py",
    ]
    environment = pytest_options["env"]
    for name, directory in (
        ("HOPE_SYNTHETIC_RECEIPT_DIR", "receipts"),
        ("HOPE_SYNTHETIC_REGIME_RECEIPT_DIR", "regimes"),
        ("HOPE_SYNTHETIC_HOLDOUT_RECEIPT_DIR", "holdouts"),
        ("HOPE_SYNTHETIC_RANKING_RECEIPT_DIR", "rankings"),
    ):
        assert environment[name] == str(tmp_path / directory)
        assert (tmp_path / directory).is_dir()

    preview_command = calls[2][0]
    assert preview_command[-8:] == [
        "--regime-directory",
        str(tmp_path / "regimes"),
        "--holdout-directory",
        str(tmp_path / "holdouts"),
        "--ranking-directory",
        str(tmp_path / "rankings"),
        "--postgres-major",
        "17",
    ]
    evidence, postgres, metrics = result
    assert json.loads(evidence)["receipts"] == {"case.json": "{}"}
    assert postgres == "17"
    expected = {"kept": 1}
    if qualification:
        expected["canonical_result"] = {"large": "qualification-only"}
    assert json.loads(metrics)["cases"] == {"case.json": expected}


def test_runtime_metrics_plugin_ignores_other_producer_modules() -> None:
    plugin_path = ROOT / "deploy/synthetic_research/runtime_receipt.py"
    specification = importlib.util.spec_from_file_location(
        "synthetic_runtime_receipt_under_test", plugin_path
    )
    assert specification and specification.loader
    plugin = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(plugin)
    item = SimpleNamespace(module=SimpleNamespace(__name__="test_regime_hypotheses"))

    plugin.pytest_runtest_setup(item)

    assert not hasattr(item, "runtime_refresh")


def test_runtime_qualification_requires_complete_research_matrices(monkeypatch) -> None:
    qualification_path = ROOT / "deploy/synthetic_research/qualification.py"
    monkeypatch.syspath_prepend(str(qualification_path.parent))
    specification = importlib.util.spec_from_file_location(
        "synthetic_research_qualification_under_test", qualification_path
    )
    assert specification and specification.loader
    qualification = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(qualification)

    bound = {"sha256": "a" * 64, "receipt": "{}"}
    holdout = {
        "source_commit": "a" * 40,
        "tested_commit": "b" * 40,
        "evidence": "{}",
        "sha256": "c" * 64,
    }
    evidence = {
        "schema": "hope.synthetic-preview.v1",
        "manifest": "{}",
        "receipts": {},
        "regime_evidence": {market: dict(bound) for market in qualification.MARKETS},
        "holdout_evidence": {
            market: {name: dict(holdout) for name in qualification.HYPOTHESES}
            for market in qualification.MARKETS
        },
        "ranking_evidence": {
            market: {name: dict(bound) for name in qualification.REGIMES}
            for market in qualification.MARKETS
        },
    }
    qualification.assert_complete_research_evidence({"evidence": json.dumps(evidence)})

    del evidence["ranking_evidence"]["USA"]["SIDEWAYS"]
    try:
        qualification.assert_complete_research_evidence({"evidence": json.dumps(evidence)})
    except AssertionError:
        pass
    else:
        raise AssertionError("incomplete served ranking matrix was accepted")
