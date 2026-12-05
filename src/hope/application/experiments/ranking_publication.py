"""Digest-bound publication contract for research-only strategy rankings."""

from __future__ import annotations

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


def ranking_publication_receipt(
    policy: RegimeRankingPolicy,
    result: RegimeRankingResult,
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
        "policy_sha256", "policy", "result_sha256", "result",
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
