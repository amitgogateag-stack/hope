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
