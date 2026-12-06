"""Fail-closed verification for served synthetic-runtime qualification bundles."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from hope.api.dashboard_regimes import verified_synthetic_regimes
from hope.application.experiments.regime_hypotheses import (
    HYPOTHESES as HYPOTHESIS_BINDINGS,
    ResearchHypothesis,
)
from hope.application.experiments.ranking_publication import (
    verify_ranking_publication_receipt,
)


SCHEMA = "hope.synthetic-served-runtime-qualification.v1"
FILES = frozenset({
    "database-inventory.json",
    "evidence.json",
    "metrics.json",
    "qualification.json",
})
SUMMARY_KEYS = frozenset({
    "admission_authority",
    "database_inventory_sha256",
    "database_inventory_unchanged",
    "evidence_sha256",
    "holdout_studies",
    "live_enabled",
    "metrics_sha256",
    "operational_paper",
    "postgres_major",
    "ranking_publications",
    "regime_markets",
    "scenario_receipts",
    "schema",
    "source_commit",
    "tested_commit",
})
COMMIT = re.compile(r"[a-f0-9]{40}")
MARKETS = frozenset({"INDIA", "USA"})
HYPOTHESES = frozenset({
    "BREAKOUT",
    "DEFENSIVE_RELATIVE_STRENGTH",
    "RELATIVE_STRENGTH_RECOVERY",
    "RSI2_REVERSAL",
})
REGIMES = frozenset({"BEAR_TREND", "BULL_TREND", "RECOVERY", "SIDEWAYS"})
SCENARIOS = {
    f"SYNTHETIC_LAB_{market}_{scenario}.json": (market, scenario)
    for market in MARKETS
    for scenario in ("FILLED", "NO_TRADE", "RISK_BLOCKED")
}
REGIME_FIELDS = {
    "schema", "market", "source_commit", "tested_commit", "postgres_major",
    "generated_at", "projection",
}
HOLDOUT_FIELDS = {
    "schema", "market", "hypothesis", "regime", "strategy_family",
    "study_sha256", "minimum_completed_trades", "sample_sufficient", "folds",
}
HOLDOUT_FOLD_FIELDS = {
    "start", "end", "trace", "bars_sha256", "fills", "decisions", "measurements",
}


def _read(path: Path, limit: int = 700_000) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o022:
            raise ValueError(f"untrusted qualification file: {path.name}")
        if not 0 < metadata.st_size <= limit:
            raise ValueError(f"invalid qualification file size: {path.name}")
        value = stream.read(limit + 1)
        if len(value) != metadata.st_size:
            raise ValueError(f"qualification file changed while reading: {path.name}")
        return value


def _object(raw: bytes, name: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid qualification JSON: {name}") from error
    if type(value) is not dict:
        raise ValueError(f"invalid qualification object: {name}")
    return value


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical_object(value: object, name: str) -> dict[str, Any]:
    if type(value) is not str:
        raise ValueError(f"invalid nested qualification payload: {name}")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid nested qualification JSON: {name}") from error
    canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
    if type(parsed) is not dict or value not in {canonical, canonical + "\n"}:
        raise ValueError(f"noncanonical nested qualification payload: {name}")
    return parsed


def _aware_time(value: object) -> datetime:
    if type(value) is not str:
        raise ValueError("qualification holdout window mismatch")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("qualification holdout window mismatch") from error
    if parsed.utcoffset() is None:
        raise ValueError("qualification holdout window mismatch")
    return parsed


def _completed_trades(value: object) -> int:
    if type(value) is not str:
        raise ValueError("qualification holdout measurement mismatch")
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as error:
        raise ValueError("qualification holdout measurement mismatch") from error
    if not parsed.is_finite() or parsed < 0 or parsed != parsed.to_integral_value():
        raise ValueError("qualification holdout measurement mismatch")
    return int(parsed)


def _verify_regime_payload(
    regime: dict[str, Any], *, market: str, source_commit: str,
    tested_commit: str, postgres_major: int,
) -> None:
    if (
        set(regime) != REGIME_FIELDS
        or regime.get("schema") != "hope.synthetic-regime-receipt.v1"
        or regime.get("market") != market
        or regime.get("source_commit") != source_commit
        or regime.get("tested_commit") != tested_commit
        or regime.get("postgres_major") != postgres_major
    ):
        raise ValueError("qualification regime receipt mismatch")
    try:
        generated = datetime.fromisoformat(regime["generated_at"])
    except (TypeError, ValueError) as error:
        raise ValueError("qualification regime receipt mismatch") from error
    if generated.utcoffset() is None:
        raise ValueError("qualification regime receipt mismatch")
    projection = verified_synthetic_regimes(
        regime.get("projection"), generated=generated, observed_at=generated,
    )
    if (
        projection != regime.get("projection")
        or not projection["markets"][market]["history"]
        or any(
            projection["markets"][other]["history"]
            for other in MARKETS if other != market
        )
    ):
        raise ValueError("qualification regime receipt mismatch")


def _verify_holdout_payload(
    holdout: dict[str, Any], *, market: str, hypothesis: str,
) -> None:
    try:
        hypothesis_value = ResearchHypothesis(hypothesis)
    except ValueError as error:
        raise ValueError("qualification holdout receipt mismatch") from error
    expected_regime, expected_family = HYPOTHESIS_BINDINGS[hypothesis_value]
    minimum = holdout.get("minimum_completed_trades")
    folds = holdout.get("folds")
    if (
        set(holdout) != HOLDOUT_FIELDS
        or holdout.get("schema") != "hope.research.synthetic-hypothesis-evidence.v1"
        or holdout.get("market") != market
        or holdout.get("hypothesis") != hypothesis
        or holdout.get("regime") != expected_regime.value
        or holdout.get("strategy_family") != expected_family
        or not re.fullmatch(r"[a-f0-9]{64}", str(holdout.get("study_sha256", "")))
        or type(minimum) is not int
        or minimum < 1
        or type(holdout.get("sample_sufficient")) is not bool
        or not isinstance(folds, list)
        or not folds
    ):
        raise ValueError("qualification holdout receipt mismatch")
    completed = 0
    previous_end = None
    for fold in folds:
        if (
            type(fold) is not dict
            or set(fold) != HOLDOUT_FOLD_FIELDS
            or not re.fullmatch(r"[a-f0-9]{64}", str(fold.get("bars_sha256", "")))
            or any(type(fold.get(field)) is not list for field in ("trace", "fills", "decisions"))
            or type(fold.get("measurements")) is not dict
        ):
            raise ValueError("qualification holdout fold mismatch")
        start, end = _aware_time(fold["start"]), _aware_time(fold["end"])
        if start >= end or (previous_end is not None and previous_end > start):
            raise ValueError("qualification holdout window mismatch")
        previous_end = end
        completed += _completed_trades(fold["measurements"].get("completed_trades"))
        for entry in fold["trace"]:
            if not isinstance(entry, dict) or entry.get("reason") != "REGIME_DECISION_UNAVAILABLE":
                continue
            if not start <= _aware_time(entry.get("at")) < end:
                raise ValueError("qualification holdout window mismatch")
    if holdout["sample_sufficient"] is not (completed >= minimum):
        raise ValueError("qualification holdout sample mismatch")


def _verify_receipt_payloads(
    evidence: dict[str, Any],
    *,
    source_commit: str,
    tested_commit: str,
    postgres_major: int,
) -> None:
    receipts = evidence["receipts"]
    manifest = _canonical_object(evidence.get("manifest"), "manifest")
    manifest_keys = {
        "independent_production_admission", "live_enabled", "operational_paper",
        "receipts", "schema_version", "scope", "source_commit", "tested_commit",
    }
    if (
        set(manifest) != manifest_keys
        or manifest.get("schema_version") != 1
        or manifest.get("scope") != "SYNTHETIC_LAB_RECEIPT_BUNDLE"
        or manifest.get("source_commit") != source_commit
        or manifest.get("tested_commit") != tested_commit
        or manifest.get("independent_production_admission") is not False
        or manifest.get("operational_paper") is not False
        or manifest.get("live_enabled") is not False
        or type(manifest.get("receipts")) is not dict
        or set(manifest["receipts"]) != set(SCENARIOS)
        or set(receipts) != set(SCENARIOS)
    ):
        raise ValueError("qualification scenario manifest mismatch")
    for name, (market, scenario) in SCENARIOS.items():
        raw = receipts[name]
        receipt = _canonical_object(raw, name)
        if (
            manifest["receipts"].get(name) != _digest(raw.encode())
            or receipt.get("scope") != "SYNTHETIC_LAB"
            or receipt.get("market") != market
            or receipt.get("scenario") != scenario
            or receipt.get("source_commit") != source_commit
            or receipt.get("tested_commit") != tested_commit
            or receipt.get("independent_production_admission") is not False
            or receipt.get("operational_paper") is not False
            or receipt.get("live_enabled") is not False
        ):
            raise ValueError("qualification scenario receipt mismatch")

    for market in MARKETS:
        regime_bound = evidence["regime_evidence"][market]
        if type(regime_bound) is not dict or set(regime_bound) != {"receipt", "sha256"}:
            raise ValueError("qualification regime receipt mismatch")
        regime_raw = regime_bound["receipt"]
        regime = _canonical_object(regime_raw, f"regime:{market}")
        if (
            regime_bound.get("sha256") != _digest(regime_raw.encode())
        ):
            raise ValueError("qualification regime receipt mismatch")
        _verify_regime_payload(
            regime,
            market=market,
            source_commit=source_commit,
            tested_commit=tested_commit,
            postgres_major=postgres_major,
        )

        for hypothesis in HYPOTHESES:
            holdout_bound = evidence["holdout_evidence"][market][hypothesis]
            if (
                type(holdout_bound) is not dict
                or set(holdout_bound) != {"evidence", "sha256", "source_commit", "tested_commit"}
                or holdout_bound.get("source_commit") != source_commit
                or holdout_bound.get("tested_commit") != tested_commit
            ):
                raise ValueError("qualification holdout receipt mismatch")
            holdout_raw = holdout_bound["evidence"]
            holdout = _canonical_object(holdout_raw, f"holdout:{market}:{hypothesis}")
            if (
                holdout_bound.get("sha256") != _digest(holdout_raw.encode())
            ):
                raise ValueError("qualification holdout receipt mismatch")
            _verify_holdout_payload(
                holdout, market=market, hypothesis=hypothesis,
            )

        for regime_name in REGIMES:
            ranking_bound = evidence["ranking_evidence"][market][regime_name]
            if type(ranking_bound) is not dict or set(ranking_bound) != {"receipt", "sha256"}:
                raise ValueError("qualification ranking receipt mismatch")
            ranking_raw = ranking_bound["receipt"]
            if type(ranking_raw) is not str:
                raise ValueError("qualification ranking receipt mismatch")
            try:
                result = verify_ranking_publication_receipt(
                    ranking_raw,
                    source_commit=source_commit,
                    tested_commit=tested_commit,
                )
            except ValueError as error:
                raise ValueError("qualification ranking receipt mismatch") from error
            if (
                ranking_bound.get("sha256") != _digest(ranking_raw.encode())
                or result.get("market") != market
                or result.get("regime") != regime_name
                or result.get("research_only") is not True
            ):
                raise ValueError("qualification ranking receipt mismatch")


def verify(
    directory: Path,
    *,
    source_commit: str,
    tested_commit: str,
    postgres_major: int,
) -> dict[str, Any]:
    """Verify a self-contained synthetic qualification bundle and return its summary."""
    if not COMMIT.fullmatch(source_commit) or not COMMIT.fullmatch(tested_commit):
        raise ValueError("invalid expected commit")
    if postgres_major not in {16, 17}:
        raise ValueError("unsupported PostgreSQL major")
    directory_mode = directory.lstat()
    if not stat.S_ISDIR(directory_mode.st_mode) or directory_mode.st_mode & 0o022:
        raise ValueError("untrusted qualification directory")
    names = {entry.name for entry in directory.iterdir()}
    if names != FILES:
        raise ValueError("qualification file set mismatch")

    raw = {name: _read(directory / name) for name in FILES}
    evidence = _object(raw["evidence.json"], "evidence.json")
    metrics = _object(raw["metrics.json"], "metrics.json")
    summary = _object(raw["qualification.json"], "qualification.json")
    try:
        inventory = json.loads(raw["database-inventory.json"])
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid qualification JSON: database-inventory.json") from error

    canonical_summary = (
        json.dumps(summary, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    if raw["qualification.json"] != canonical_summary or set(summary) != SUMMARY_KEYS:
        raise ValueError("noncanonical qualification summary")
    expected_identity = (SCHEMA, source_commit, tested_commit, postgres_major)
    observed_identity = (
        summary.get("schema"),
        summary.get("source_commit"),
        summary.get("tested_commit"),
        summary.get("postgres_major"),
    )
    if observed_identity != expected_identity:
        raise ValueError("qualification identity mismatch")
    if (
        summary.get("database_inventory_unchanged") is not True
        or summary.get("admission_authority") is not False
        or summary.get("operational_paper") is not False
        or summary.get("live_enabled") is not False
    ):
        raise ValueError("qualification safety state mismatch")

    for field, name in (
        ("evidence_sha256", "evidence.json"),
        ("metrics_sha256", "metrics.json"),
        ("database_inventory_sha256", "database-inventory.json"),
    ):
        if summary.get(field) != _digest(raw[name]):
            raise ValueError(f"qualification digest mismatch: {field}")

    receipts = evidence.get("receipts")
    regimes = evidence.get("regime_evidence")
    holdouts = evidence.get("holdout_evidence")
    rankings = evidence.get("ranking_evidence")
    if (
        set(evidence) != {
            "schema", "manifest", "receipts", "regime_evidence",
            "holdout_evidence", "ranking_evidence",
        }
        or evidence.get("schema") != "hope.synthetic-preview.v1"
        or type(receipts) is not dict
        or type(regimes) is not dict
        or type(holdouts) is not dict
        or type(rankings) is not dict
        or set(regimes) != MARKETS
        or set(holdouts) != MARKETS
        or set(rankings) != MARKETS
        or any(type(holdouts[market]) is not dict for market in MARKETS)
        or any(type(rankings[market]) is not dict for market in MARKETS)
        or any(set(holdouts[market]) != HYPOTHESES for market in MARKETS)
        or any(set(rankings[market]) != REGIMES for market in MARKETS)
        or set(metrics) != {"cases", "evidence_sha256"}
        or type(metrics["cases"]) is not dict
        or set(metrics["cases"]) != set(receipts)
        or metrics["evidence_sha256"] != summary["evidence_sha256"]
    ):
        raise ValueError("qualification evidence linkage mismatch")
    counts = (
        len(receipts),
        len(regimes),
        sum(len(value) for value in holdouts.values()),
        sum(len(value) for value in rankings.values()),
    )
    if counts != (
        summary.get("scenario_receipts"),
        summary.get("regime_markets"),
        summary.get("holdout_studies"),
        summary.get("ranking_publications"),
    ):
        raise ValueError("qualification evidence count mismatch")
    _verify_receipt_payloads(
        evidence,
        source_commit=source_commit,
        tested_commit=tested_commit,
        postgres_major=postgres_major,
    )

    if type(inventory) is not list or not inventory:
        raise ValueError("invalid database inventory")
    normalized: list[tuple[str, int, str]] = []
    for row in inventory:
        if (
            type(row) is not list
            or len(row) != 3
            or type(row[0]) is not str
            or not row[0]
            or type(row[1]) is not int
            or row[1] <= 0
            or type(row[2]) is not str
            or not row[2]
        ):
            raise ValueError("invalid database inventory row")
        normalized.append((row[0], row[1], row[2]))
    names = {row[0] for row in normalized}
    oids = {row[1] for row in normalized}
    if (
        normalized != sorted(normalized)
        or len(names) != len(normalized)
        or len(oids) != len(normalized)
    ):
        raise ValueError("invalid database inventory ordering")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--tested-commit", required=True)
    parser.add_argument("--postgres-major", type=int, required=True)
    args = parser.parse_args()
    verify(
        args.directory,
        source_commit=args.source_commit,
        tested_commit=args.tested_commit,
        postgres_major=args.postgres_major,
    )


if __name__ == "__main__":
    main()
