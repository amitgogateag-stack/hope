"""Digest-bound publication contract for research-only strategy rankings."""

from __future__ import annotations

from dataclasses import fields
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from re import fullmatch

from hope.application.experiments.config_hash import canonical_json
from hope.application.experiments.regime_hypotheses import HYPOTHESES, ResearchHypothesis
from hope.application.experiments.strategy_ranking import (
    RegimeRankingPolicy,
    RegimeRankingResult,
    _result_payload,
    _strict_object,
    _candidate,
)
from hope.application.experiments.synthetic_hypothesis_study import (
    HypothesisFoldResult,
    HypothesisStudyResult,
)
from hope.domain.strategy_family import ResearchMarket, ResearchRegime


_RESULT_FIELDS = {
    "schema", "policy_sha256", "market", "regime", "currency",
    "research_only", "candidates",
}
_RANKED_FIELDS = {
    "rank", "study_sha256", "evidence_sha256", "hypothesis",
    "strategy_family", "worst_fold_return", "total_return",
    "maximum_drawdown", "completed_trades",
}
_STUDY_FIELDS = {
    "schema", "market", "hypothesis", "regime", "strategy_family",
    "study_sha256", "minimum_completed_trades", "sample_sufficient", "folds",
}
_FOLD_FIELDS = {"start", "end", "trace", "bars_sha256", "fills", "decisions", "measurements"}
_MEASUREMENT_FIELDS = {
    item.name for item in fields(HypothesisFoldResult)
    if item.name not in {"test_start", "test_end"}
}


def ranking_publication_receipt(
    policy: RegimeRankingPolicy,
    result: RegimeRankingResult,
    studies: tuple[HypothesisStudyResult, ...],
    *,
    source_commit: str,
    tested_commit: str,
) -> str:
    """Bind a research-only ranking to exact source and tested commits."""
    if (not isinstance(policy, RegimeRankingPolicy)
            or not isinstance(result, RegimeRankingResult)
            or any(not fullmatch(r"[a-f0-9]{40}", value)
                   for value in (source_commit, tested_commit))):
        raise ValueError("REGIME_RANKING_PUBLICATION_IDENTITY_INVALID")
    candidates = tuple(_candidate(study) for study in studies)
    identities = tuple(sorted(candidate.study_sha256 for candidate in candidates))
    if identities != policy.expected_study_sha256s:
        raise ValueError("REGIME_RANKING_PUBLICATION_INVENTORY_INVALID")
    evidence = {
        study.study_sha256: study.evidence_json
        for study in studies
    }
    if (len(evidence) != len(studies)
            or any(canonical_json(_strict_object(value)) != value for value in evidence.values())):
        raise ValueError("REGIME_RANKING_PUBLICATION_STUDY_INVALID")
    ranked = {candidate.study_sha256: candidate for candidate in result.candidates}
    if (set(ranked) != set(evidence)
            or any(ranked[candidate.study_sha256].evidence_sha256 != candidate.evidence_sha256
                   for candidate in candidates)):
        raise ValueError("REGIME_RANKING_PUBLICATION_BINDING_INVALID")
    expected = canonical_json(_result_payload(
        result.policy_sha256, result.market, result.regime,
        result.currency, result.candidates,
    ))
    if (result.policy_sha256 != policy.digest or result.research_only is not True
            or result.evidence_json != expected
            or sha256(result.evidence_json.encode("utf-8")).hexdigest() != result.evidence_sha256):
        raise ValueError("REGIME_RANKING_PUBLICATION_BINDING_INVALID")
    return canonical_json({
        "schema": "hope.research.regime-ranking-receipt.v1",
        "source_commit": source_commit,
        "tested_commit": tested_commit,
        "research_only": True,
        "policy_sha256": policy.digest,
        "policy": policy.evidence_json,
        "result_sha256": result.evidence_sha256,
        "result": result.evidence_json,
        "studies": [evidence[identity] for identity in sorted(evidence)],
    })


def _decimal(value: object, reason: str) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(reason)
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(reason) from exc
    if not parsed.is_finite():
        raise ValueError(reason)
    return parsed


def _window(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("REGIME_RANKING_PUBLICATION_WINDOW_INVALID")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("REGIME_RANKING_PUBLICATION_WINDOW_INVALID") from exc
    if parsed.utcoffset() is None:
        raise ValueError("REGIME_RANKING_PUBLICATION_WINDOW_INVALID")
    return parsed


def _verified_studies(
    values: list[str], policy: RegimeRankingPolicy,
) -> dict[str, dict[str, object]]:
    verified: dict[str, dict[str, object]] = {}
    order = []
    common_windows = None
    for value in values:
        study = _strict_object(value)
        if (set(study) != _STUDY_FIELDS
                or study.get("schema") != "hope.research.synthetic-hypothesis-evidence.v1"
                or canonical_json(study) != value
                or study.get("market") != policy.market.value
                or study.get("regime") != policy.regime.value
                or study.get("sample_sufficient") is not True
                or type(study.get("minimum_completed_trades")) is not int
                or study["minimum_completed_trades"] < 1):
            raise ValueError("REGIME_RANKING_PUBLICATION_STUDY_INVALID")
        identity = study.get("study_sha256")
        if not isinstance(identity, str) or not fullmatch(r"[a-f0-9]{64}", identity):
            raise ValueError("REGIME_RANKING_PUBLICATION_STUDY_INVALID")
        try:
            hypothesis = ResearchHypothesis(study["hypothesis"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("REGIME_RANKING_PUBLICATION_STUDY_INVALID") from exc
        expected_regime, family = HYPOTHESES[hypothesis]
        if expected_regime is not policy.regime or study.get("strategy_family") != family:
            raise ValueError("REGIME_RANKING_PUBLICATION_STUDY_INVALID")
        folds = study.get("folds")
        if not isinstance(folds, list) or len(folds) < policy.minimum_folds:
            raise ValueError("REGIME_RANKING_PUBLICATION_STUDY_INVALID")
        windows = []
        returns = []
        drawdowns = []
        completed = 0
        for fold in folds:
            if not isinstance(fold, dict) or set(fold) != _FOLD_FIELDS:
                raise ValueError("REGIME_RANKING_PUBLICATION_FOLD_INVALID")
            start, end = _window(fold["start"]), _window(fold["end"])
            bars_sha256 = fold.get("bars_sha256")
            if (start >= end or (windows and windows[-1][1] > start)
                    or not isinstance(bars_sha256, str)
                    or not fullmatch(r"[a-f0-9]{64}", bars_sha256)
                    or any(not isinstance(fold.get(name), list)
                           for name in ("trace", "fills", "decisions"))):
                raise ValueError("REGIME_RANKING_PUBLICATION_FOLD_INVALID")
            windows.append((start, end))
            measurements = fold.get("measurements")
            if not isinstance(measurements, dict) or set(measurements) != _MEASUREMENT_FIELDS:
                raise ValueError("REGIME_RANKING_PUBLICATION_FOLD_INVALID")
            trade_count = _decimal(
                measurements.get("completed_trades"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID",
            )
            if trade_count != trade_count.to_integral_value() or trade_count < 0:
                raise ValueError("REGIME_RANKING_PUBLICATION_METRIC_INVALID")
            completed += int(trade_count)
            pending = _decimal(
                measurements.get("pending_orders"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID",
            )
            open_quantity = _decimal(
                measurements.get("open_quantity"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID",
            )
            missing = _decimal(
                measurements.get("missing_regime_decisions"),
                "REGIME_RANKING_PUBLICATION_METRIC_INVALID",
            )
            matched = _decimal(
                measurements.get("matched_trade_lots"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID",
            )
            if pending != 0 or open_quantity != 0 or missing != 0 or matched != trade_count:
                raise ValueError("REGIME_RANKING_PUBLICATION_UNSETTLED_STUDY")
            returns.append(_decimal(
                measurements.get("return_over_cash"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID",
            ))
            drawdown = _decimal(
                measurements.get("drawdown"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID",
            )
            if not Decimal(0) <= drawdown <= Decimal(1):
                raise ValueError("REGIME_RANKING_PUBLICATION_METRIC_INVALID")
            drawdowns.append(drawdown)
        window_tuple = tuple(windows)
        if common_windows is None:
            common_windows = window_tuple
        elif common_windows != window_tuple:
            raise ValueError("REGIME_RANKING_PUBLICATION_WINDOW_INVALID")
        if completed < study["minimum_completed_trades"] or completed < policy.minimum_completed_trades:
            raise ValueError("REGIME_RANKING_PUBLICATION_SAMPLE_INVALID")
        if identity in verified:
            raise ValueError("REGIME_RANKING_PUBLICATION_INVENTORY_INVALID")
        verified[identity] = {
            "evidence_sha256": sha256(value.encode("utf-8")).hexdigest(),
            "hypothesis": hypothesis,
            "strategy_family": family,
            "worst_fold_return": min(returns),
            "total_return": sum(returns, Decimal(0)),
            "maximum_drawdown": max(drawdowns),
            "completed_trades": completed,
        }
        order.append(identity)
    if tuple(order) != tuple(sorted(order)) or tuple(order) != policy.expected_study_sha256s:
        raise ValueError("REGIME_RANKING_PUBLICATION_INVENTORY_INVALID")
    return verified


def verify_ranking_publication_receipt(
    value: str,
    *,
    source_commit: str,
    tested_commit: str,
) -> dict[str, object]:
    """Verify a canonical ranking receipt without granting execution authority."""
    receipt = _strict_object(value)
    fields = {
        "schema", "source_commit", "tested_commit", "research_only",
        "policy_sha256", "policy", "result_sha256", "result", "studies",
    }
    if (set(receipt) != fields
            or receipt.get("schema") != "hope.research.regime-ranking-receipt.v1"
            or receipt.get("source_commit") != source_commit
            or receipt.get("tested_commit") != tested_commit
            or receipt.get("research_only") is not True
            or any(not fullmatch(r"[a-f0-9]{40}", item)
                   for item in (source_commit, tested_commit))):
        raise ValueError("REGIME_RANKING_PUBLICATION_IDENTITY_INVALID")
    policy_json, result_json = receipt.get("policy"), receipt.get("result")
    if (not isinstance(policy_json, str) or not isinstance(result_json, str)
            or canonical_json(receipt) != value):
        raise ValueError("REGIME_RANKING_PUBLICATION_BINDING_INVALID")
    if (sha256(policy_json.encode("utf-8")).hexdigest() != receipt.get("policy_sha256")
            or sha256(result_json.encode("utf-8")).hexdigest() != receipt.get("result_sha256")):
        raise ValueError("REGIME_RANKING_PUBLICATION_BINDING_INVALID")
    policy_data = _strict_object(policy_json)
    result_data = _strict_object(result_json)
    policy_fields = {
        "schema", "market", "regime", "currency", "expected_study_sha256s",
        "minimum_folds", "minimum_completed_trades",
    }
    if (set(policy_data) != policy_fields
            or policy_data.get("schema") != "hope.research.regime-ranking-policy.v1"
            or canonical_json(policy_data) != policy_json
            or set(result_data) != _RESULT_FIELDS
            or result_data.get("schema") != "hope.research.regime-ranking-result.v1"
            or canonical_json(result_data) != result_json
            or result_data.get("research_only") is not True
            or result_data.get("policy_sha256") != receipt.get("policy_sha256")):
        raise ValueError("REGIME_RANKING_PUBLICATION_BINDING_INVALID")
    try:
        policy = RegimeRankingPolicy(
            ResearchMarket(policy_data["market"]),
            ResearchRegime(policy_data["regime"]),
            policy_data["currency"],
            tuple(policy_data["expected_study_sha256s"]),
            policy_data["minimum_folds"],
            policy_data["minimum_completed_trades"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("REGIME_RANKING_PUBLICATION_POLICY_INVALID") from exc
    if (policy.digest != receipt.get("policy_sha256")
            or (result_data.get("market"), result_data.get("regime"), result_data.get("currency"))
            != (policy.market.value, policy.regime.value, policy.currency)):
        raise ValueError("REGIME_RANKING_PUBLICATION_SCOPE_INVALID")
    rows = result_data.get("candidates")
    if not isinstance(rows, list) or len(rows) != len(policy.expected_study_sha256s):
        raise ValueError("REGIME_RANKING_PUBLICATION_INVENTORY_INVALID")
    published_studies = receipt.get("studies")
    if (not isinstance(published_studies, list)
            or len(published_studies) != len(policy.expected_study_sha256s)
            or any(not isinstance(item, str) for item in published_studies)):
        raise ValueError("REGIME_RANKING_PUBLICATION_INVENTORY_INVALID")
    verified_studies = _verified_studies(published_studies, policy)
    studies = []
    evidence_digests = []
    ordering = []
    for rank, row in enumerate(rows, start=1):
        if (not isinstance(row, dict) or set(row) != _RANKED_FIELDS
                or row.get("rank") != rank
                or not fullmatch(r"[a-f0-9]{64}", row.get("study_sha256", ""))
                or not fullmatch(r"[a-f0-9]{64}", row.get("evidence_sha256", ""))
                or type(row.get("completed_trades")) is not int
                or row["completed_trades"] < policy.minimum_completed_trades):
            raise ValueError("REGIME_RANKING_PUBLICATION_CANDIDATE_INVALID")
        try:
            hypothesis = ResearchHypothesis(row["hypothesis"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("REGIME_RANKING_PUBLICATION_CANDIDATE_INVALID") from exc
        expected_regime, expected_family = HYPOTHESES[hypothesis]
        drawdown = _decimal(row.get("maximum_drawdown"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID")
        worst = _decimal(row.get("worst_fold_return"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID")
        total = _decimal(row.get("total_return"), "REGIME_RANKING_PUBLICATION_METRIC_INVALID")
        if (expected_regime is not policy.regime
                or row.get("strategy_family") != expected_family
                or not Decimal(0) <= drawdown <= Decimal(1)):
            raise ValueError("REGIME_RANKING_PUBLICATION_CANDIDATE_INVALID")
        study = verified_studies.get(row["study_sha256"])
        if (study is None or study["evidence_sha256"] != row["evidence_sha256"]
                or study["hypothesis"] != hypothesis
                or study["strategy_family"] != row["strategy_family"]
                or study["worst_fold_return"] != worst
                or study["total_return"] != total
                or study["maximum_drawdown"] != drawdown
                or study["completed_trades"] != row["completed_trades"]):
            raise ValueError("REGIME_RANKING_PUBLICATION_STUDY_BINDING_INVALID")
        studies.append(row["study_sha256"])
        evidence_digests.append(row["evidence_sha256"])
        ordering.append((worst, total, drawdown, row["completed_trades"], row["study_sha256"]))
    if (tuple(sorted(studies)) != policy.expected_study_sha256s
            or len(set(studies)) != len(studies)
            or len(set(evidence_digests)) != len(evidence_digests)):
        raise ValueError("REGIME_RANKING_PUBLICATION_INVENTORY_INVALID")
    expected_order = sorted(
        ordering, key=lambda item: (-item[0], -item[1], item[2], -item[3], item[4]),
    )
    if ordering != expected_order:
        raise ValueError("REGIME_RANKING_PUBLICATION_ORDER_INVALID")
    return result_data
