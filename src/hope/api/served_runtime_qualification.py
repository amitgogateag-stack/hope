"""Fail-closed verification for served synthetic-runtime qualification bundles."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import runpy
import stat
from datetime import datetime
from decimal import Decimal, InvalidOperation
from itertools import islice
from pathlib import Path
from typing import Any
from uuid import UUID

from hope.api.dashboard_regimes import verified_synthetic_regimes
from hope.application.backtests.certified_evidence import (
    CERTIFIED_BACKTEST_EVIDENCE_FIELDS,
    CERTIFIED_BACKTEST_EVIDENCE_SCHEMA,
    CERTIFIED_BACKTEST_PROVENANCE_FIELDS,
    CERTIFIED_RESEARCH_PROVENANCE_FIELDS,
)
from hope.application.backtests.evidence import read_backtest_result_projection
from hope.application.experiments.regime_hypotheses import (
    HYPOTHESES as HYPOTHESIS_BINDINGS,
    ResearchHypothesis,
)
from hope.application.experiments.ranking_publication import (
    verify_ranking_publication_receipt,
)
from hope.application.experiments.research_runs import research_result_fingerprint


SCHEMA = "hope.synthetic-served-runtime-qualification.v2"
METRICS_LIMIT = 3_100_000
FILES = frozenset({
    "database-inventory-after.json",
    "database-inventory-before.json",
    "evidence.json",
    "metrics.json",
    "qualification.json",
})
SUMMARY_KEYS = frozenset({
    "admission_authority",
    "database_inventory_after_sha256",
    "database_inventory_before_sha256",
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
METRIC_FIELDS = {
    "canonical_result",
    "research_evidence_recorded_at", "point_in_time_as_of", "result_fingerprint",
    "max_drawdown", "total_return", "backtest_realized_pnl",
    "backtest_unrealized_pnl", "backtest_commissions", "equity_curve",
    "trade_analytics", "unfilled_orders", "simulated_outcome", "simulated_reason",
}
TRADE_METRIC_FIELDS = {
    "completed_trades", "gross_profit", "gross_loss", "net_profit", "net_loss",
    "net_profit_factor", "turnover",
}
EQUITY_CURVE_FIELDS = {"valuation_count", "points"}
SIMULATED_REASONS = {
    "FILLED": "PORTFOLIO_RISK_APPROVED",
    "NO_TRADE": "NO_SIGNAL",
    "RISK_BLOCKED": "MAX_POSITION_NOTIONAL_EXCEEDED",
}


def _read(directory_fd: int, name: str, limit: int = 700_000) -> bytes:
    descriptor = os.open(
        name,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
        dir_fd=directory_fd,
    )
    with os.fdopen(descriptor, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o022:
            raise ValueError(f"untrusted qualification file: {name}")
        if not 0 < metadata.st_size <= limit:
            raise ValueError(f"invalid qualification file size: {name}")
        value = stream.read(limit + 1)
        if len(value) != metadata.st_size:
            raise ValueError(f"qualification file changed while reading: {name}")
        return value


def _bounded_directory_names(directory_fd: int) -> list[str]:
    """Inspect at most one entry beyond the exact qualification inventory."""
    with os.scandir(directory_fd) as entries:
        return [entry.name for entry in islice(entries, len(FILES) + 1)]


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


def _decimal(value: object, *, nullable: bool = False) -> Decimal | None:
    if nullable and value is None:
        return None
    if type(value) is not str:
        raise ValueError("qualification metric mismatch")
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as error:
        raise ValueError("qualification metric mismatch") from error
    if not parsed.is_finite():
        raise ValueError("qualification metric mismatch")
    return parsed


def _scenario_verifier() -> Any:
    root = Path(__file__).resolve().parents[3]
    verifier = runpy.run_path(str(root / "tests/synthetic_receipt_bundle.py"))
    return verifier["verify_receipt_payload"]


def _canonical_uuid(value: object) -> bool:
    if type(value) is not str:
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _verify_certified_provenance(
    value: dict[str, Any], *, point_in_time: datetime,
) -> None:
    execution = value.get("execution_provenance")
    research = value.get("research_provenance")
    if (
        type(execution) is not dict
        or set(execution) != set(CERTIFIED_BACKTEST_PROVENANCE_FIELDS)
        or type(research) is not dict
        or set(research) != set(CERTIFIED_RESEARCH_PROVENANCE_FIELDS)
        or not re.fullmatch(
            r"M2-VARIANT-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}",
            str(execution.get("experiment_id", "")),
        )
        or execution.get("strategy_version") != "v1"
        or execution.get("code_commit") != "m2-synthetic-fixture"
        or not _canonical_uuid(execution.get("strategy_id"))
        or not _canonical_uuid(execution.get("strategy_version_id"))
        or not re.fullmatch(
            r"[a-f0-9]{64}", str(execution.get("configuration_hash", ""))
        )
        or research.get("environment") != "BACKTEST"
        or any(
            not _canonical_uuid(research.get(field))
            for field in (
                "strategy_version_id", "dataset_version_id",
                "universe_version_id",
            )
        )
        or any(
            not re.fullmatch(r"[a-f0-9]{64}", str(research.get(field, "")))
            for field in (
                "configuration_hash", "universe_membership_hash",
                "market_data_manifest_hash", "run_fingerprint",
            )
        )
        or any(
            execution.get(field) != research.get(field)
            for field in (
                "experiment_id", "strategy_version_id", "configuration_hash",
            )
        )
        or research.get("as_of") != point_in_time.isoformat()
    ):
        raise ValueError("qualification certified provenance mismatch")
    identity = {
        field: research[field]
        for field in CERTIFIED_RESEARCH_PROVENANCE_FIELDS
        if field != "run_fingerprint"
    }
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    if _digest(canonical.encode()) != research["run_fingerprint"]:
        raise ValueError("qualification certified provenance mismatch")


def _verify_metric_payload(
    metric: object, *, receipt: dict[str, Any], scenario: str,
) -> None:
    if type(metric) is not dict or set(metric) != METRIC_FIELDS:
        raise ValueError("qualification metric mismatch")
    recorded = _aware_time(metric.get("research_evidence_recorded_at"))
    point_in_time = _aware_time(metric.get("point_in_time_as_of"))
    snapshot_time = _aware_time(receipt.get("snapshot", {}).get("generated_at"))
    market_time = _aware_time(
        receipt.get("snapshot", {}).get("projections", {})
        .get("market_data", {}).get("latest_event_at")
    )
    total_return = _decimal(metric.get("total_return"))
    max_drawdown = _decimal(metric.get("max_drawdown"))
    realized = _decimal(metric.get("backtest_realized_pnl"), nullable=True)
    unrealized = _decimal(metric.get("backtest_unrealized_pnl"), nullable=True)
    commissions = _decimal(metric.get("backtest_commissions"), nullable=True)
    canonical_result, result_fingerprint = research_result_fingerprint(
        metric.get("canonical_result")
    )
    if (
        type(canonical_result) is not dict
        or set(canonical_result) != set(CERTIFIED_BACKTEST_EVIDENCE_FIELDS)
        or canonical_result.get("schema") != CERTIFIED_BACKTEST_EVIDENCE_SCHEMA
        or result_fingerprint != metric.get("result_fingerprint")
    ):
        raise ValueError("qualification result fingerprint mismatch")
    _verify_certified_provenance(
        canonical_result, point_in_time=point_in_time,
    )
    backtest = canonical_result.get("backtest")
    if type(backtest) is not dict:
        raise ValueError("qualification result fingerprint mismatch")
    read_backtest_result_projection(backtest)
    backtest_result = backtest["result"]
    backtest_metrics = backtest_result["metrics"]
    valuations = backtest_result["valuations"]
    last_valuation = valuations[-1] if valuations else {}
    if total_return is None or max_drawdown is None:
        raise ValueError("qualification metric mismatch")
    if (
        not point_in_time <= recorded <= snapshot_time
        or point_in_time != market_time
        or not re.fullmatch(r"[a-f0-9]{64}", str(metric.get("result_fingerprint", "")))
        or max_drawdown < 0
        or total_return != _decimal(receipt["research_summary"]["total_return"])
        or max_drawdown != max(Decimal(0), -total_return)
        or type(metric.get("unfilled_orders")) is not int
        or metric["unfilled_orders"] < 0
        or metric.get("simulated_outcome") != scenario
        or metric.get("simulated_reason") != SIMULATED_REASONS[scenario]
        or backtest_metrics.get("total_return") != metric.get("total_return")
        or backtest_metrics.get("max_drawdown") != metric.get("max_drawdown")
        or len(backtest_result["unfilled_order_ids"]) != metric["unfilled_orders"]
        or last_valuation.get("realized_pnl") != metric.get("backtest_realized_pnl")
        or last_valuation.get("unrealized_pnl") != metric.get("backtest_unrealized_pnl")
        or last_valuation.get("commissions") != metric.get("backtest_commissions")
    ):
        raise ValueError("qualification metric mismatch")

    expected_fills = int(scenario == "FILLED")
    expected_commissions = Decimal("0.20004") if expected_fills else Decimal(0)
    expected_unrealized = Decimal("-0.04") if expected_fills else Decimal(0)
    if realized is None or unrealized is None or commissions is None:
        raise ValueError("qualification metric mismatch")
    if (
        realized != Decimal(0)
        or unrealized != expected_unrealized
        or commissions != expected_commissions
        or metric["unfilled_orders"] != 0
        or total_return != (realized + unrealized - commissions) / Decimal(1000)
    ):
        raise ValueError("qualification metric mismatch")

    trade = metric.get("trade_analytics")
    if (
        type(trade) is not dict
        or set(trade) != TRADE_METRIC_FIELDS
        or type(trade.get("completed_trades")) is not int
        or trade["completed_trades"] < 0
    ):
        raise ValueError("qualification trade metric mismatch")
    for field in ("gross_profit", "gross_loss", "net_profit", "net_loss", "turnover"):
        value = _decimal(trade.get(field))
        if value is None or value < 0:
            raise ValueError("qualification trade metric mismatch")
    factor = _decimal(trade.get("net_profit_factor"), nullable=True)
    if (
        (_decimal(trade["net_loss"]) == 0 and factor is not None)
        or (_decimal(trade["net_loss"]) != 0 and (factor is None or factor < 0))
        or trade["completed_trades"] != 0
        or any(
            _decimal(trade[field]) != 0
            for field in ("gross_profit", "gross_loss", "net_profit", "net_loss")
        )
        or _decimal(trade["turnover"])
        != (Decimal("200.04") if expected_fills else Decimal(0))
    ):
        raise ValueError("qualification trade metric mismatch")

    curve = metric.get("equity_curve")
    valuation_count = len(valuations)
    point_count = min(valuation_count, 32)
    indices = (
        range(valuation_count)
        if valuation_count <= point_count
        else (index * (valuation_count - 1) // (point_count - 1)
              for index in range(point_count))
    )
    expected_curve = {
        "valuation_count": valuation_count,
        "points": [
            [valuations[index]["as_of"], valuations[index]["equity"]]
            for index in indices
        ],
    }
    if (
        type(curve) is not dict
        or set(curve) != EQUITY_CURVE_FIELDS
        or type(curve.get("valuation_count")) is not int
        or curve["valuation_count"] != receipt.get("persisted_bars")
        or type(curve.get("points")) is not list
        or len(curve["points"]) != min(curve["valuation_count"], 32)
        or curve != expected_curve
    ):
        raise ValueError("qualification equity curve mismatch")
    previous = None
    equities: list[Decimal] = []
    for point in curve["points"]:
        if type(point) is not list or len(point) != 2:
            raise ValueError("qualification equity curve mismatch")
        observed = _aware_time(point[0])
        if previous is not None and observed < previous:
            raise ValueError("qualification equity curve mismatch")
        previous = observed
        equity = _decimal(point[1])
        if equity is None or equity < 0:
            raise ValueError("qualification equity curve mismatch")
        equities.append(equity)
    expected_equity = (
        _decimal(receipt["portfolio"]["equity"])
        if expected_fills else Decimal("1000")
    )
    if (
        previous != point_in_time
        or equities[0] != Decimal("1000")
        or _decimal(curve["points"][-1][1]) != expected_equity
        or not set(equities) <= {Decimal("1000"), expected_equity}
    ):
        raise ValueError("qualification equity curve mismatch")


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
    metrics: dict[str, Any],
    *,
    source_commit: str,
    tested_commit: str,
    postgres_major: int,
) -> None:
    receipts = evidence["receipts"]
    verify_scenario = _scenario_verifier()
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
        try:
            receipt = verify_scenario(
                name,
                raw,
                source_commit=source_commit,
                tested_commit=tested_commit,
            )
        except ValueError as error:
            raise ValueError("qualification scenario receipt mismatch") from error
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
        _verify_metric_payload(
            metrics["cases"][name], receipt=receipt, scenario=scenario,
        )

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
    directory_fd = os.open(
        directory,
        os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW,
    )
    try:
        directory_mode = os.fstat(directory_fd)
        if (
            not stat.S_ISDIR(directory_mode.st_mode)
            or directory_mode.st_mode & 0o022
        ):
            raise ValueError("untrusted qualification directory")
        names = _bounded_directory_names(directory_fd)
        if len(names) != len(FILES) or set(names) != FILES:
            raise ValueError("qualification file set mismatch")

        raw = {
            name: _read(
                directory_fd,
                name,
                METRICS_LIMIT if name == "metrics.json" else 700_000,
            )
            for name in FILES
        }
        if sorted(_bounded_directory_names(directory_fd)) != sorted(names):
            raise ValueError("qualification directory changed during validation")
    finally:
        os.close(directory_fd)
    evidence = _object(raw["evidence.json"], "evidence.json")
    metrics = _object(raw["metrics.json"], "metrics.json")
    summary = _object(raw["qualification.json"], "qualification.json")
    try:
        inventory = json.loads(raw["database-inventory-before.json"])
        inventory_after = json.loads(raw["database-inventory-after.json"])
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid qualification database inventory JSON") from error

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
    if (
        raw["database-inventory-before.json"]
        != raw["database-inventory-after.json"]
        or inventory != inventory_after
    ):
        raise ValueError("qualification database inventory changed")

    for field, name in (
        ("evidence_sha256", "evidence.json"),
        ("metrics_sha256", "metrics.json"),
        ("database_inventory_before_sha256", "database-inventory-before.json"),
        ("database_inventory_after_sha256", "database-inventory-after.json"),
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
        metrics,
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
    inventory_names = {row[0] for row in normalized}
    oids = {row[1] for row in normalized}
    if (
        normalized != sorted(normalized)
        or len(inventory_names) != len(normalized)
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
