"""Build static disposable-test evidence; never connect to a database or provider."""

from __future__ import annotations

import argparse
import hashlib
import json
import runpy
import tempfile
from pathlib import Path


def build_preview(directory: Path, output: Path, *, source: str, tested: str) -> dict:
    root = Path(__file__).resolve().parents[3]
    verifier = runpy.run_path(str(root / "tests/synthetic_receipt_bundle.py"))
    names = verifier["EXPECTED_RECEIPTS"]
    # Verify a copy: original CI evidence and its manifest must remain unchanged.
    raw_manifest = (directory / "SYNTHETIC_LAB_MANIFEST.json").read_bytes()
    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary)
        for name in names:
            raw = (directory / name).read_bytes()
            if len(raw) > 100_000:
                raise ValueError("RECEIPT_TOO_LARGE")
            (scratch / name).write_bytes(raw)
        verifier["verify_and_manifest"](
            scratch, source_commit=source, tested_commit=tested
        )
        if raw_manifest != (scratch / "SYNTHETIC_LAB_MANIFEST.json").read_bytes():
            raise ValueError("CI_MANIFEST_MISMATCH")
    if {p.name for p in directory.glob("*.json")} != names | {
        "SYNTHETIC_LAB_MANIFEST.json"
    }:
        raise ValueError("RECEIPT_SET_MISMATCH")
    evidence = {
        "schema": "hope.synthetic-preview.v1",
        "manifest": raw_manifest.decode(),
        "receipts": {name: (directory / name).read_text() for name in sorted(names)},
    }
    payload = (
        json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    digest = hashlib.sha256(payload).hexdigest()
    output.mkdir(parents=True, exist_ok=False)
    (output / "evidence.json").write_bytes(payload)
    assets = root / "docs/dashboard"
    html = (assets / "synthetic.html").read_text(encoding="utf-8")
    html = html.replace("__EVIDENCE_SHA256__", digest).replace(
        "__SOURCE_COMMIT__", source
    )
    (output / "index.html").write_text(html, encoding="utf-8")
    (output / "synthetic.js").write_bytes((assets / "synthetic.js").read_bytes())
    manifest = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(output.iterdir())
    }
    (output / "FILES.sha256.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--tested", required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            build_preview(
                args.directory, args.output, source=args.source, tested=args.tested
            )
        )
    )


if __name__ == "__main__":
    main()
