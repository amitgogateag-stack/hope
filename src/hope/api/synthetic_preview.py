"""Build static disposable-test evidence; never connect to a database or provider."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import runpy
import stat
import tempfile
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Collection

from hope.api.dashboard_regimes import verified_synthetic_regimes
from hope.api.snapshot_contract import strict_json
from hope.application.experiments.regime_hypotheses import HYPOTHESES, ResearchHypothesis
from hope.application.experiments.ranking_publication import verify_ranking_publication_receipt
from hope.domain.strategy_family import ResearchRegime


def _verify_exact_directory(
    directory: Path | int, expected: Collection[str], mismatch: str,
) -> None:
    """Inspect only the exact inventory plus one lookahead entry."""
    expected_names = frozenset(expected)
    with os.scandir(directory) as entries:
        names = [
            entry.name for entry in islice(entries, len(expected_names) + 1)
        ]
    if len(names) != len(expected_names) or set(names) != expected_names:
        raise ValueError(mismatch)


@contextmanager
def _pinned_exact_directory(
    directory: Path, expected: Collection[str], mismatch: str,
):
    descriptor = os.open(
        directory,
        os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW,
    )
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o022:
            raise ValueError("UNTRUSTED_RECEIPT_DIRECTORY")
        _verify_exact_directory(descriptor, expected, mismatch)
        yield descriptor
    finally:
        os.close(descriptor)


def _read_pinned_receipt(
    directory_fd: int, name: str, limit: int, too_large: str,
) -> bytes:
    descriptor = os.open(
        name,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
        dir_fd=directory_fd,
    )
    with os.fdopen(descriptor, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o022:
            raise ValueError("UNTRUSTED_RECEIPT_FILE")
        if metadata.st_size > limit:
            raise ValueError(too_large)
        raw = stream.read(limit + 1)
        if not 0 < len(raw) <= limit or len(raw) != metadata.st_size:
            raise ValueError("RECEIPT_FILE_CHANGED")
        return raw


def _regime_evidence(directory: Path, *, source: str, tested: str, postgres_major: int) -> dict:
    markets = ("INDIA", "USA")
    names = {f"SYNTHETIC_REGIME_{market}.json" for market in markets}
    fields = {"schema", "market", "source_commit", "tested_commit", "postgres_major", "generated_at", "projection"}
    evidence = {}
    with _pinned_exact_directory(
        directory, names, "REGIME_RECEIPT_SET_MISMATCH",
    ) as directory_fd:
        for market in markets:
            raw = _read_pinned_receipt(
                directory_fd, f"SYNTHETIC_REGIME_{market}.json", 16384,
                "REGIME_RECEIPT_TOO_LARGE",
            )
            receipt = strict_json(raw)
            if (not isinstance(receipt, dict) or set(receipt) != fields
                    or receipt["schema"] != "hope.synthetic-regime-receipt.v1"
                    or receipt["market"] != market or receipt["source_commit"] != source
                    or receipt["tested_commit"] != tested or type(receipt["postgres_major"]) is not int
                    or receipt["postgres_major"] != postgres_major):
                raise ValueError("REGIME_RECEIPT_IDENTITY_MISMATCH")
            generated = datetime.fromisoformat(receipt["generated_at"])
            if generated.utcoffset() is None:
                raise ValueError("REGIME_RECEIPT_TIME_INVALID")
            projection = verified_synthetic_regimes(receipt["projection"], generated=generated, observed_at=generated)
            if (projection != receipt["projection"] or not projection["markets"][market]["history"]
                    or any(projection["markets"][other]["history"] for other in markets if other != market)):
                raise ValueError("REGIME_RECEIPT_PROJECTION_MISMATCH")
            evidence[market] = {"sha256": hashlib.sha256(raw).hexdigest(), "receipt": raw.decode("utf-8")}
        _verify_exact_directory(directory_fd, names, "REGIME_RECEIPT_SET_MISMATCH")
    return evidence


def _holdout_evidence(directory: Path, *, source: str, tested: str) -> dict:
    markets = ("INDIA", "USA")
    filenames = {
        (market, item.value): f"SYNTHETIC_HOLDOUT_{market}_{item.value}.json"
        for market in markets for item in ResearchHypothesis
    }
    names = set(filenames.values())
    studies: dict[str, dict] = {market: {} for market in markets}
    study_fields = {
        "schema", "market", "hypothesis", "regime", "strategy_family",
        "study_sha256", "minimum_completed_trades", "sample_sufficient", "folds",
    }
    with _pinned_exact_directory(
        directory, names, "HOLDOUT_RECEIPT_SET_MISMATCH",
    ) as directory_fd:
        for (market, hypothesis), name in filenames.items():
            raw = _read_pinned_receipt(
                directory_fd, name, 65536, "HOLDOUT_RECEIPT_TOO_LARGE",
            )
            receipt = strict_json(raw)
            if (not isinstance(receipt, dict)
                    or set(receipt) != {"source_commit", "tested_commit", "evidence", "sha256"}
                    or receipt["source_commit"] != source or receipt["tested_commit"] != tested
                    or not isinstance(receipt["evidence"], str)
                    or hashlib.sha256(receipt["evidence"].encode()).hexdigest() != receipt["sha256"]):
                raise ValueError("HOLDOUT_RECEIPT_IDENTITY_MISMATCH")
            study = strict_json(receipt["evidence"].encode())
            expected_regime, expected_family = HYPOTHESES[ResearchHypothesis(hypothesis)]
            if (not isinstance(study, dict) or set(study) != study_fields
                    or study.get("market") != market
                    or study.get("hypothesis") != hypothesis
                    or study.get("regime") != expected_regime.value
                    or study.get("strategy_family") != expected_family
                    or study.get("schema") != "hope.research.synthetic-hypothesis-evidence.v1"):
                raise ValueError("HOLDOUT_RECEIPT_SCOPE_MISMATCH")
            _verify_missing_regime_windows(study.get("folds"))
            studies[market][hypothesis] = receipt
        _verify_exact_directory(directory_fd, names, "HOLDOUT_RECEIPT_SET_MISMATCH")
    return studies


def _verify_missing_regime_windows(folds: object) -> None:
    if not isinstance(folds, list):
        raise ValueError("HOLDOUT_WINDOW_INVALID")
    for fold in folds:
        if not isinstance(fold, dict):
            raise ValueError("HOLDOUT_WINDOW_INVALID")
        trace = fold.get("trace", [])
        if not isinstance(trace, list):
            raise ValueError("HOLDOUT_MISSING_REGIME_INVALID")
        for entry in trace:
            if not isinstance(entry, dict) or entry.get("reason") != "REGIME_DECISION_UNAVAILABLE":
                continue
            try:
                start = datetime.fromisoformat(fold["start"])
                end = datetime.fromisoformat(fold["end"])
                decision = datetime.fromisoformat(entry["at"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError("HOLDOUT_MISSING_REGIME_INVALID") from error
            if (any(value.utcoffset() is None for value in (start, end, decision))
                    or not start <= decision < end):
                raise ValueError("HOLDOUT_MISSING_REGIME_INVALID")


def _ranking_evidence(directory: Path, *, source: str, tested: str) -> dict:
    markets = ("INDIA", "USA")
    regimes = tuple(item.value for item in ResearchRegime)
    filenames = {
        (market, regime): f"SYNTHETIC_RANKING_{market}_{regime}.json"
        for market in markets for regime in regimes
    }
    names = set(filenames.values())
    evidence: dict[str, dict] = {market: {} for market in markets}
    with _pinned_exact_directory(
        directory, names, "RANKING_RECEIPT_SET_MISMATCH",
    ) as directory_fd:
        for (market, regime), name in filenames.items():
            raw = _read_pinned_receipt(
                directory_fd, name, 32768, "RANKING_RECEIPT_TOO_LARGE",
            )
            try:
                receipt = raw.decode("utf-8")
            except UnicodeDecodeError as error:
                raise ValueError("RANKING_RECEIPT_ENCODING_INVALID") from error
            result = verify_ranking_publication_receipt(
                receipt, source_commit=source, tested_commit=tested,
            )
            if (result.get("market"), result.get("regime"), result.get("research_only")) != (
                market, regime, True,
            ):
                raise ValueError("RANKING_RECEIPT_SCOPE_MISMATCH")
            evidence[market][regime] = {
                "sha256": hashlib.sha256(raw).hexdigest(), "receipt": receipt,
            }
        _verify_exact_directory(directory_fd, names, "RANKING_RECEIPT_SET_MISMATCH")
    return evidence


def build_preview(directory: Path, output: Path, *, source: str, tested: str,
                  regime_directory: Path | None = None, postgres_major: int | None = None,
                  holdout_directory: Path | None = None,
                  ranking_directory: Path | None = None) -> dict:
    root = Path(__file__).resolve().parents[3]
    verifier = runpy.run_path(str(root / "tests/synthetic_receipt_bundle.py"))
    names = verifier["EXPECTED_RECEIPTS"]
    expected_names = set(names) | {"SYNTHETIC_LAB_MANIFEST.json"}
    # Verify a copy: original CI evidence and its manifest must remain unchanged.
    with _pinned_exact_directory(
        directory, expected_names, "RECEIPT_SET_MISMATCH",
    ) as directory_fd:
        raw_manifest = _read_pinned_receipt(
            directory_fd, "SYNTHETIC_LAB_MANIFEST.json", 100_000,
            "RECEIPT_TOO_LARGE",
        )
        raw_receipts = {}
        with tempfile.TemporaryDirectory() as temporary:
            scratch = Path(temporary)
            for name in names:
                raw = _read_pinned_receipt(
                    directory_fd, name, 100_000, "RECEIPT_TOO_LARGE",
                )
                raw_receipts[name] = raw
                (scratch / name).write_bytes(raw)
            verifier["verify_and_manifest"](
                scratch, source_commit=source, tested_commit=tested
            )
            if raw_manifest != (scratch / "SYNTHETIC_LAB_MANIFEST.json").read_bytes():
                raise ValueError("CI_MANIFEST_MISMATCH")
        _verify_exact_directory(directory_fd, expected_names, "RECEIPT_SET_MISMATCH")
    evidence = {
        "schema": "hope.synthetic-preview.v1",
        "manifest": raw_manifest.decode(),
        "receipts": {
            name: raw_receipts[name].decode("utf-8") for name in sorted(names)
        },
    }
    if regime_directory is not None:
        if postgres_major not in (16, 17):
            raise ValueError("REGIME_RECEIPT_POSTGRES_MAJOR_REQUIRED")
        evidence["regime_evidence"] = _regime_evidence(
            regime_directory, source=source, tested=tested, postgres_major=postgres_major,
        )
    if holdout_directory is not None:
        evidence["holdout_evidence"] = _holdout_evidence(holdout_directory, source=source, tested=tested)
    if ranking_directory is not None:
        evidence["ranking_evidence"] = _ranking_evidence(
            ranking_directory, source=source, tested=tested,
        )
    payload = (
        json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    if len(payload) > 650000:
        raise ValueError("PREVIEW_EVIDENCE_TOO_LARGE")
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
    parser.add_argument("--regime-directory", type=Path)
    parser.add_argument("--holdout-directory", type=Path)
    parser.add_argument("--ranking-directory", type=Path)
    parser.add_argument("--postgres-major", type=int, choices=(16, 17))
    args = parser.parse_args()
    print(
        json.dumps(
            build_preview(
                args.directory, args.output, source=args.source, tested=args.tested,
                regime_directory=args.regime_directory, postgres_major=args.postgres_major,
                holdout_directory=args.holdout_directory,
                ranking_directory=args.ranking_directory,
            )
        )
    )


if __name__ == "__main__":
    main()
