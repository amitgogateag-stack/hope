"""Deterministic, regime-scoped ranking of comparable research holdouts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import json
from itertools import pairwise
from re import fullmatch

from hope.application.experiments.config_hash import canonical_json
from hope.application.experiments.market_regime import _utc
from hope.application.experiments.regime_hypotheses import HYPOTHESES, ResearchHypothesis
from hope.application.experiments.synthetic_hypothesis_study import (
    HypothesisFoldResult,
    HypothesisStudyResult,
)
from hope.domain.strategy_family import RESEARCH_CURRENCIES, ResearchMarket, ResearchRegime


@dataclass(frozen=True, slots=True)
class RegimeRankingPolicy:
    market: ResearchMarket
    regime: ResearchRegime
    currency: str
    expected_study_sha256s: tuple[str, ...]
    minimum_folds: int
    minimum_completed_trades: int

    def __post_init__(self) -> None:
        studies = self.expected_study_sha256s
        if not isinstance(self.market, ResearchMarket) or not isinstance(self.regime, ResearchRegime):
            raise ValueError("REGIME_RANKING_SCOPE_INVALID")
        if self.currency != RESEARCH_CURRENCIES[self.market]:
            raise ValueError("REGIME_RANKING_CURRENCY_INVALID")
        if (len(studies) < 2 or studies != tuple(sorted(studies)) or len(set(studies)) != len(studies)
                or any(not fullmatch(r"[a-f0-9]{64}", value) for value in studies)):
            raise ValueError("REGIME_RANKING_STUDY_INVENTORY_INVALID")
        if (type(self.minimum_folds) is not int or self.minimum_folds < 1
                or type(self.minimum_completed_trades) is not int
                or self.minimum_completed_trades < 1):
            raise ValueError("REGIME_RANKING_SAMPLE_POLICY_INVALID")

    @property
    def evidence_json(self) -> str:
        return canonical_json({
            "schema": "hope.research.regime-ranking-policy.v1",
            "market": self.market.value,
            "regime": self.regime.value,
            "currency": self.currency,
            "expected_study_sha256s": list(self.expected_study_sha256s),
            "minimum_folds": self.minimum_folds,
            "minimum_completed_trades": self.minimum_completed_trades,
        })

    @property
    def digest(self) -> str:
        return sha256(self.evidence_json.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class RegimeRankingCandidate:
    market: ResearchMarket
    regime: ResearchRegime
    currency: str
    hypothesis: ResearchHypothesis
    strategy_family: str
    study_sha256: str
    evidence_sha256: str
    folds: tuple[HypothesisFoldResult, ...]
    sample_sufficient: bool


@dataclass(frozen=True, slots=True)
class RankedRegimeCandidate:
    rank: int
    study_sha256: str
    evidence_sha256: str
    hypothesis: ResearchHypothesis
    strategy_family: str
    worst_fold_return: Decimal
    total_return: Decimal
    maximum_drawdown: Decimal
    completed_trades: int


@dataclass(frozen=True, slots=True)
class RegimeRankingResult:
    policy_sha256: str
    evidence_sha256: str
    evidence_json: str
    market: ResearchMarket
    regime: ResearchRegime
    currency: str
    candidates: tuple[RankedRegimeCandidate, ...]
    research_only: bool = True


def _result_payload(
    policy_sha256: str,
    market: ResearchMarket,
    regime: ResearchRegime,
    currency: str,
    candidates: tuple[RankedRegimeCandidate, ...],
) -> dict[str, object]:
    return {
        "schema": "hope.research.regime-ranking-result.v1",
        "policy_sha256": policy_sha256,
        "market": market.value,
        "regime": regime.value,
        "currency": currency,
        "research_only": True,
        "candidates": [
            {
                "rank": row.rank,
                "study_sha256": row.study_sha256,
                "evidence_sha256": row.evidence_sha256,
                "hypothesis": row.hypothesis.value,
                "strategy_family": row.strategy_family,
                "worst_fold_return": str(row.worst_fold_return),
                "total_return": str(row.total_return),
                "maximum_drawdown": str(row.maximum_drawdown),
                "completed_trades": row.completed_trades,
            }
            for row in candidates
        ],
    }


def _strict_object(value: str) -> dict[str, object]:
    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in items:
            if key in result:
                raise ValueError("REGIME_RANKING_EVIDENCE_INVALID")
            result[key] = item
        return result

    try:
        parsed = json.loads(value, object_pairs_hook=pairs)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("REGIME_RANKING_EVIDENCE_INVALID") from exc
    if not isinstance(parsed, dict):
        raise ValueError("REGIME_RANKING_EVIDENCE_INVALID")
    return parsed


def _candidate(study: HypothesisStudyResult) -> RegimeRankingCandidate:
    if not isinstance(study, HypothesisStudyResult):
        raise ValueError("REGIME_RANKING_STUDY_INVALID")
    if sha256(study.evidence_json.encode("utf-8")).hexdigest() != study.evidence_sha256:
        raise ValueError("REGIME_RANKING_EVIDENCE_DIGEST_MISMATCH")
    if (not fullmatch(r"[a-f0-9]{64}", study.study_sha256)
            or not fullmatch(r"[a-f0-9]{64}", study.evidence_sha256)):
        raise ValueError("REGIME_RANKING_EVIDENCE_DIGEST_MISMATCH")
    evidence = _strict_object(study.evidence_json)
    fields = {
        "schema", "market", "hypothesis", "regime", "strategy_family",
        "study_sha256", "minimum_completed_trades", "sample_sufficient", "folds",
    }
    if set(evidence) != fields or evidence.get("schema") != "hope.research.synthetic-hypothesis-evidence.v1":
        raise ValueError("REGIME_RANKING_EVIDENCE_SCOPE_MISMATCH")
    try:
        market = ResearchMarket(evidence["market"])
        hypothesis = ResearchHypothesis(evidence["hypothesis"])
        regime = ResearchRegime(evidence["regime"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("REGIME_RANKING_EVIDENCE_SCOPE_MISMATCH") from exc
    expected_regime, family = HYPOTHESES[hypothesis]
    if (market is not study.market or evidence.get("study_sha256") != study.study_sha256
            or evidence.get("sample_sufficient") is not study.sample_sufficient
            or regime is not expected_regime or evidence.get("strategy_family") != family):
        raise ValueError("REGIME_RANKING_EVIDENCE_SCOPE_MISMATCH")
    minimum = evidence.get("minimum_completed_trades")
    if (type(minimum) is not int or minimum < 1
            or type(study.sample_sufficient) is not bool
            or study.sample_sufficient is not (sum(fold.completed_trades for fold in study.folds) >= minimum)):
        raise ValueError("REGIME_RANKING_EVIDENCE_SAMPLE_MISMATCH")
    rows = evidence.get("folds")
    windows = tuple((_utc(fold.test_start), _utc(fold.test_end)) for fold in study.folds)
    if (not windows or any(start >= end for start, end in windows)
            or any(left[1] > right[0] for left, right in pairwise(windows))
            or not isinstance(rows, list) or len(rows) != len(study.folds)):
        raise ValueError("REGIME_RANKING_FOLD_EVIDENCE_MISMATCH")
    for row, fold in zip(rows, study.folds, strict=True):
        expected_measurements = {
            name: None if value is None else str(value)
            for name, value in asdict(fold).items()
            if name not in {"test_start", "test_end"}
        }
        if (not isinstance(row, dict)
                or set(row) != {"start", "end", "trace", "bars_sha256", "fills", "decisions", "measurements"}
                or row.get("start") != _utc(fold.test_start).isoformat()
                or row.get("end") != _utc(fold.test_end).isoformat()
                or not isinstance(row.get("trace"), list)
                or not isinstance(row.get("fills"), list)
                or not isinstance(row.get("decisions"), list)
                or not isinstance(row.get("bars_sha256"), str)
                or not fullmatch(r"[a-f0-9]{64}", row["bars_sha256"])
                or row.get("measurements") != expected_measurements):
            raise ValueError("REGIME_RANKING_FOLD_EVIDENCE_MISMATCH")
    return RegimeRankingCandidate(
        market, regime, RESEARCH_CURRENCIES[market], hypothesis, family,
        study.study_sha256, study.evidence_sha256, study.folds, study.sample_sufficient,
    )


def rank_hypothesis_studies(
    policy: RegimeRankingPolicy,
    studies: tuple[HypothesisStudyResult, ...],
    *,
    expected_policy_sha256: str,
) -> RegimeRankingResult:
    """Rank comparable holdouts without granting PAPER or LIVE authority.

    Ordering is deliberately transparent and dimensionless: higher worst-fold
    return, higher total return, lower maximum drawdown, then more completed
    trades. The study digest is the deterministic final tie-breaker.
    """
    if not isinstance(policy, RegimeRankingPolicy) or policy.digest != expected_policy_sha256:
        raise ValueError("REGIME_RANKING_PREDECLARATION_MISMATCH")
    candidates = tuple(_candidate(study) for study in studies)
    identities = tuple(sorted(candidate.study_sha256 for candidate in candidates))
    if identities != policy.expected_study_sha256s:
        raise ValueError("REGIME_RANKING_INCOMPLETE_INVENTORY")

    windows = None
    aggregates: list[tuple[RegimeRankingCandidate, Decimal, Decimal, Decimal, int]] = []
    for candidate in candidates:
        if (candidate.market is not policy.market or candidate.regime is not policy.regime
                or candidate.currency != policy.currency):
            raise ValueError("REGIME_RANKING_INCOMPARABLE_SCOPE")
        if not candidate.sample_sufficient or len(candidate.folds) < policy.minimum_folds:
            raise ValueError("REGIME_RANKING_SAMPLE_INSUFFICIENT")
        candidate_windows = tuple((_utc(fold.test_start), _utc(fold.test_end)) for fold in candidate.folds)
        if windows is None:
            windows = candidate_windows
        elif candidate_windows != windows:
            raise ValueError("REGIME_RANKING_INCOMPARABLE_WINDOWS")
        if any(
            fold.pending_orders or fold.open_quantity or fold.missing_regime_decisions
            or fold.matched_trade_lots != fold.completed_trades
            or not fold.return_over_cash.is_finite() or not fold.drawdown.is_finite()
            or not Decimal(0) <= fold.drawdown <= Decimal(1)
            for fold in candidate.folds
        ):
            raise ValueError("REGIME_RANKING_UNSETTLED_OR_INVALID_FOLD")
        completed = sum(fold.completed_trades for fold in candidate.folds)
        if completed < policy.minimum_completed_trades:
            raise ValueError("REGIME_RANKING_SAMPLE_INSUFFICIENT")
        aggregates.append((
            candidate,
            min(fold.return_over_cash for fold in candidate.folds),
            sum((fold.return_over_cash for fold in candidate.folds), Decimal(0)),
            max(fold.drawdown for fold in candidate.folds),
            completed,
        ))

    ordered = sorted(
        aggregates,
        key=lambda item: (-item[1], -item[2], item[3], -item[4], item[0].study_sha256),
    )
    ranked = tuple(
        RankedRegimeCandidate(
            index, candidate.study_sha256, candidate.evidence_sha256,
            candidate.hypothesis, candidate.strategy_family,
            worst, total, drawdown, completed,
        )
        for index, (candidate, worst, total, drawdown, completed) in enumerate(ordered, start=1)
    )
    result_json = canonical_json(_result_payload(
        policy.digest, policy.market, policy.regime, policy.currency, ranked,
    ))
    result_evidence = sha256(result_json.encode("utf-8")).hexdigest()
    return RegimeRankingResult(
        policy.digest, result_evidence, result_json, policy.market, policy.regime,
        policy.currency, ranked,
    )
