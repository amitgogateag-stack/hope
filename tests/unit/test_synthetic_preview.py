from contextlib import nullcontext
import hashlib
import json
import os
from types import SimpleNamespace

import pytest
from synthetic_receipt_bundle import verify_and_manifest
from test_synthetic_receipt_bundle import SOURCE, TESTED, _bundle

import hope.api.synthetic_preview as synthetic_preview
from hope.api.synthetic_preview import build_preview
from hope.application.experiments.regime_hypotheses import HYPOTHESES, ResearchHypothesis
from hope.application.experiments.ranking_publication import ranking_publication_receipt
from hope.application.experiments.strategy_ranking import rank_hypothesis_studies
from hope.domain.strategy_family import ResearchMarket, ResearchRegime
from test_strategy_ranking import _policy, _study


def _rankings(directory, *, crossed_scope=False):
    directory.mkdir()
    hypothesis_by_regime = {regime: hypothesis for hypothesis, (regime, _) in HYPOTHESES.items()}
    for market in ResearchMarket:
        for regime in ResearchRegime:
            actual_market = ResearchMarket.USA if crossed_scope and market is ResearchMarket.INDIA and regime is ResearchRegime.BULL_TREND else market
            hypothesis = hypothesis_by_regime[regime]
            studies = (
                _study("a", market=actual_market, hypothesis=hypothesis),
                _study("b", market=actual_market, hypothesis=hypothesis, returns=(".02", ".03")),
            )
            policy = _policy(*studies, market=actual_market, regime=regime)
            result = rank_hypothesis_studies(
                policy, studies, expected_policy_sha256=policy.digest,
            )
            receipt = ranking_publication_receipt(
                policy, result, studies, source_commit=SOURCE, tested_commit=TESTED,
            )
            (directory / f"SYNTHETIC_RANKING_{market.value}_{regime.value}.json").write_text(receipt)


def test_preview_preserves_original_evidence_and_requires_exact_manifest(tmp_path):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    before = {p.name: p.read_bytes() for p in original.iterdir()}
    hashes = build_preview(original, tmp_path / "preview", source=SOURCE, tested=TESTED)
    assert set(hashes) == {"index.html", "synthetic.js", "evidence.json"}
    assert before == {p.name: p.read_bytes() for p in original.iterdir()}
    assert "SYNTHETIC LAB" in (tmp_path / "preview/index.html").read_text(
        encoding="utf-8"
    )
    assert "Strategy ranking readiness" in (tmp_path / "preview/index.html").read_text(
        encoding="utf-8"
    )
    manifest = original / "SYNTHETIC_LAB_MANIFEST.json"
    value = json.loads(manifest.read_text())
    value["tested_commit"] = "4" * 40
    manifest.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="CI_MANIFEST_MISMATCH"):
        build_preview(original, tmp_path / "bad", source=SOURCE, tested=TESTED)
    assert not (tmp_path / "bad").exists()


def test_preview_bounds_oversized_receipt_inventory(tmp_path, monkeypatch):
    inspected = 0

    def entries():
        nonlocal inspected
        for index in range(1_000):
            inspected += 1
            yield SimpleNamespace(name=f"unexpected-{index}.json")

    monkeypatch.setattr(os, "scandir", lambda _path: nullcontext(entries()))
    with pytest.raises(ValueError, match="TEST_RECEIPT_SET_MISMATCH"):
        synthetic_preview._verify_exact_directory(
            tmp_path, {"expected-a.json", "expected-b.json"},
            "TEST_RECEIPT_SET_MISMATCH",
        )
    assert inspected == 3


def test_preview_rechecks_base_receipt_inventory_after_snapshot(
    tmp_path, monkeypatch,
):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    verify_inventory = synthetic_preview._verify_exact_directory
    calls = 0

    def change_after_snapshot(directory, expected, mismatch):
        nonlocal calls
        if mismatch == "RECEIPT_SET_MISMATCH":
            calls += 1
            if calls == 2:
                (original / "unexpected.json").write_text("{}")
        return verify_inventory(directory, expected, mismatch)

    monkeypatch.setattr(
        synthetic_preview, "_verify_exact_directory", change_after_snapshot,
    )
    with pytest.raises(ValueError, match="RECEIPT_SET_MISMATCH"):
        build_preview(
            original, tmp_path / "preview", source=SOURCE, tested=TESTED,
        )
    assert calls == 2
    assert not (tmp_path / "preview").exists()


def test_preview_pins_base_receipt_directory_during_snapshot(
    tmp_path, monkeypatch,
):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    read_receipt = synthetic_preview._read_pinned_receipt
    replaced = False

    def replace_path_before_read(directory_fd, name, limit, too_large):
        nonlocal replaced
        if not replaced:
            replaced = True
            original.rename(tmp_path / "displaced")
            replacement.rename(original)
        return read_receipt(directory_fd, name, limit, too_large)

    monkeypatch.setattr(
        synthetic_preview, "_read_pinned_receipt", replace_path_before_read,
    )
    hashes = build_preview(
        original, tmp_path / "preview", source=SOURCE, tested=TESTED,
    )

    assert replaced is True
    assert set(hashes) == {"index.html", "synthetic.js", "evidence.json"}


def test_preview_publishes_only_complete_verified_research_ranking_matrix(tmp_path):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    rankings = tmp_path / "rankings"
    _rankings(rankings)

    build_preview(
        original, tmp_path / "preview", source=SOURCE, tested=TESTED,
        ranking_directory=rankings,
    )
    evidence = json.loads((tmp_path / "preview/evidence.json").read_bytes())
    assert set(evidence["ranking_evidence"]) == {"INDIA", "USA"}
    for market in ResearchMarket:
        assert set(evidence["ranking_evidence"][market.value]) == {
            item.value for item in ResearchRegime
        }
        for regime in ResearchRegime:
            raw = (rankings / f"SYNTHETIC_RANKING_{market.value}_{regime.value}.json").read_bytes()
            assert evidence["ranking_evidence"][market.value][regime.value] == {
                "receipt": raw.decode(), "sha256": hashlib.sha256(raw).hexdigest(),
            }


def test_preview_refuses_missing_or_cross_scoped_rankings_before_output(tmp_path):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    rankings = tmp_path / "rankings"
    _rankings(rankings)
    (rankings / "SYNTHETIC_RANKING_USA_RECOVERY.json").unlink()
    with pytest.raises(ValueError, match="RANKING_RECEIPT_SET_MISMATCH"):
        build_preview(
            original, tmp_path / "missing", source=SOURCE, tested=TESTED,
            ranking_directory=rankings,
        )
    assert not (tmp_path / "missing").exists()

    crossed = tmp_path / "crossed"
    _rankings(crossed, crossed_scope=True)
    with pytest.raises(ValueError, match="RANKING_RECEIPT_SCOPE_MISMATCH"):
        build_preview(
            original, tmp_path / "crossed-output", source=SOURCE, tested=TESTED,
            ranking_directory=crossed,
        )
    assert not (tmp_path / "crossed-output").exists()


def test_preview_refuses_oversized_ranking_receipt_before_output(tmp_path):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    rankings = tmp_path / "rankings"
    _rankings(rankings)
    path = rankings / "SYNTHETIC_RANKING_INDIA_BULL_TREND.json"
    path.write_bytes(path.read_bytes() + b" " * 32769)
    with pytest.raises(ValueError, match="RANKING_RECEIPT_TOO_LARGE"):
        build_preview(
            original, tmp_path / "oversized", source=SOURCE, tested=TESTED,
            ranking_directory=rankings,
        )
    assert not (tmp_path / "oversized").exists()

def test_preview_binds_both_regime_receipts_without_rewriting_base_bundle(tmp_path):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    before = {p.name: p.read_bytes() for p in original.iterdir()}

    directory = tmp_path / "regimes"
    directory.mkdir()
    for market in ("INDIA", "USA"):
        report = {"schema": "hope.synthetic-regime-receipt.v1", "market": market,
                  "source_commit": SOURCE, "tested_commit": TESTED, "postgres_major": 16,
                  "generated_at": "2026-10-12T10:00:00+00:00",
                  "projection": {"schema": "hope.dashboard.synthetic-regimes.v1", "markets": {
                      "INDIA": {"freshness": "UNAVAILABLE", "history": []},
                      "USA": {"freshness": "UNAVAILABLE", "history": []},
                  }}}
        report["projection"]["markets"][market]["history"].append({
            "decision_at": report["generated_at"], "label": "UNKNOWN", "reason": "INSUFFICIENT_SESSIONS",
            "disposition": "NO_TRADE", "config_sha256": "1" * 64, "input_sha256": None,
            "session_end": None, "fresh_until": None,
        })
        (directory / f"SYNTHETIC_REGIME_{market}.json").write_text(json.dumps(report), encoding="utf-8")

    build_preview(original, tmp_path / "preview", source=SOURCE, tested=TESTED,
                  regime_directory=directory, postgres_major=16)
    evidence = json.loads((tmp_path / "preview/evidence.json").read_bytes())
    for market, bound in evidence["regime_evidence"].items():
        raw = (directory / f"SYNTHETIC_REGIME_{market}.json").read_bytes()
        assert bound == {"receipt": raw.decode(), "sha256": hashlib.sha256(raw).hexdigest()}
    assert evidence["manifest"].encode() == before["SYNTHETIC_LAB_MANIFEST.json"]
    assert all(value.encode() == before[name] for name, value in evidence["receipts"].items())

    with pytest.raises(ValueError, match="REGIME_RECEIPT_IDENTITY_MISMATCH"):
        build_preview(original, tmp_path / "wrong-major", source=SOURCE, tested=TESTED,
                      regime_directory=directory, postgres_major=17)
    assert not (tmp_path / "wrong-major").exists()


def test_preview_refuses_missing_regime_observations_outside_the_holdout_fold(tmp_path):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    holdouts = tmp_path / "holdouts"
    holdouts.mkdir()
    start = "2026-10-12T10:00:00+00:00"
    finish = "2026-10-12T11:00:00+00:00"
    for market in ("INDIA", "USA"):
        for hypothesis in ResearchHypothesis:
            regime, family = HYPOTHESES[hypothesis]
            evidence = json.dumps({
                "schema": "hope.research.synthetic-hypothesis-evidence.v1",
                "market": market, "hypothesis": hypothesis.value,
                "regime": regime.value, "strategy_family": family,
                "study_sha256": "1" * 64, "minimum_completed_trades": 1,
                "sample_sufficient": False,
                "folds": [{"start": start, "end": finish, "measurements": {"missing_regime_decisions": "1"},
                           "trace": [{"at": finish if market == "INDIA" else start,
                                      "reason": "REGIME_DECISION_UNAVAILABLE", "input_sha256": None}]}],
            })
            receipt = {"source_commit": SOURCE, "tested_commit": TESTED, "evidence": evidence,
                       "sha256": hashlib.sha256(evidence.encode()).hexdigest()}
            (holdouts / f"SYNTHETIC_HOLDOUT_{market}_{hypothesis.value}.json").write_text(json.dumps(receipt))

    output = tmp_path / "preview"
    with pytest.raises(ValueError, match="HOLDOUT_MISSING_REGIME_INVALID"):
        build_preview(original, output, source=SOURCE, tested=TESTED, holdout_directory=holdouts)
    assert not output.exists()


@pytest.mark.parametrize("hypothesis", list(ResearchHypothesis))
@pytest.mark.parametrize("field", ["regime", "strategy_family"])
def test_preview_refuses_crossed_hypothesis_regime_bindings_before_publication(
    tmp_path, hypothesis, field,
):
    original = tmp_path / "receipts"
    original.mkdir()
    _bundle(original)
    verify_and_manifest(original, source_commit=SOURCE, tested_commit=TESTED)
    holdouts = tmp_path / "holdouts"
    holdouts.mkdir()
    start = "2026-10-12T10:00:00+00:00"
    finish = "2026-10-12T11:00:00+00:00"

    for market in ("INDIA", "USA"):
        for item in ResearchHypothesis:
            regime, family = HYPOTHESES[item]
            study = {
                "schema": "hope.research.synthetic-hypothesis-evidence.v1",
                "market": market, "hypothesis": item.value,
                "regime": regime.value, "strategy_family": family,
                "study_sha256": "1" * 64, "minimum_completed_trades": 1,
                "sample_sufficient": False,
                "folds": [{"start": start, "end": finish, "measurements": {}, "trace": []}],
            }
            if market == "INDIA" and item is hypothesis:
                study[field] = (
                    "SIDEWAYS" if field == "regime" and regime.value != "SIDEWAYS"
                    else "BULL_TREND" if field == "regime"
                    else "CROSSED_STRATEGY_FAMILY"
                )
            evidence = json.dumps(study)
            receipt = {
                "source_commit": SOURCE, "tested_commit": TESTED, "evidence": evidence,
                "sha256": hashlib.sha256(evidence.encode()).hexdigest(),
            }
            (holdouts / f"SYNTHETIC_HOLDOUT_{market}_{item.value}.json").write_text(
                json.dumps(receipt)
            )

    output = tmp_path / "preview"
    with pytest.raises(ValueError, match="HOLDOUT_RECEIPT_SCOPE_MISMATCH"):
        build_preview(original, output, source=SOURCE, tested=TESTED, holdout_directory=holdouts)
    assert not output.exists()
