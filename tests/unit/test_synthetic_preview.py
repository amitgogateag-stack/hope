import json

import pytest
from synthetic_receipt_bundle import verify_and_manifest
from test_synthetic_receipt_bundle import SOURCE, TESTED, _bundle

from hope.api.synthetic_preview import build_preview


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
    manifest = original / "SYNTHETIC_LAB_MANIFEST.json"
    value = json.loads(manifest.read_text())
    value["tested_commit"] = "4" * 40
    manifest.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="CI_MANIFEST_MISMATCH"):
        build_preview(original, tmp_path / "bad", source=SOURCE, tested=TESTED)
    assert not (tmp_path / "bad").exists()

def test_preview_binds_both_regime_receipts_without_rewriting_base_bundle(tmp_path):
    import hashlib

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
