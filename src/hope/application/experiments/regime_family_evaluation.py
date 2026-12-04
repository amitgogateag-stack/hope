"""Bind canonical strategy research to fresh point-in-time regime evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from re import fullmatch

from hope.application.experiments.config_hash import configuration_hash
from hope.application.experiments.evaluation_protocol import ResearchEvaluationPlanDefinition
from hope.application.experiments.market_regime import RegimeDecision, _utc
from hope.application.experiments.strategy_family_evaluation import (
    BoundStrategyFamilyEvaluation,
    StrategyFamilyEvaluationBindingError,
    bind_strategy_family_evaluation,
)
from hope.application.experiments.strategy_family_registry import STRATEGY_FAMILY_REGISTRY
from hope.domain.strategy_family import ResearchMarket


@dataclass(frozen=True, slots=True)
class RegimeFamilyEligibility:
    family: str
    reason: str

    @property
    def eligible(self) -> bool:
        return self.reason == "ELIGIBLE_FOR_RESEARCH"


@dataclass(frozen=True, slots=True)
class RegimeConditionedEvaluation:
    canonical_evaluation: BoundStrategyFamilyEvaluation
    decision_at: datetime
    regime_input_sha256: str
    regime_config_sha256: str
    evidence_binding_sha256: str


def _evidence_blocker(decision: RegimeDecision, *, market: ResearchMarket, at: datetime,
                      expected_config_sha256: str) -> str | None:
    if decision.market is not market:
        return "REGIME_MARKET_MISMATCH"
    if (not fullmatch(r"[a-f0-9]{64}", expected_config_sha256)
            or decision.config_sha256 != expected_config_sha256):
        return "REGIME_CONFIG_MISMATCH"
    boundary = _utc(at)
    decided_at = _utc(decision.as_of)
    if boundary < decided_at:
        return "REGIME_DECISION_FROM_FUTURE"
    if decision.fresh_until is not None and boundary > _utc(decision.fresh_until):
        return "REGIME_EVIDENCE_STALE"
    if decision.regime is None:
        return "REGIME_UNKNOWN"
    if (decision.input_sha256 is None or not fullmatch(r"[a-f0-9]{64}", decision.input_sha256)
            or decision.reason != "PERSISTENT_CLASSIFICATION" or decision.latest_session_end is None
            or decision.fresh_until is None
            or not _utc(decision.latest_session_end) <= decided_at <= _utc(decision.fresh_until)):
        return "REGIME_EVIDENCE_INCOMPLETE"
    return None


def regime_family_eligibility(
    decision: RegimeDecision, *, market: ResearchMarket, at: datetime, expected_config_sha256: str,
) -> tuple[RegimeFamilyEligibility, ...]:
    """Report each registered family, including the reason research is blocked."""
    blocker = _evidence_blocker(decision, market=market, at=at, expected_config_sha256=expected_config_sha256)
    findings = []
    for contract in STRATEGY_FAMILY_REGISTRY:
        if blocker:
            reason = blocker
        elif market not in contract.markets:
            reason = "FAMILY_MARKET_INELIGIBLE"
        elif decision.regime not in contract.regimes:
            reason = "FAMILY_REGIME_INELIGIBLE"
        else:
            reason = "ELIGIBLE_FOR_RESEARCH"
        findings.append(RegimeFamilyEligibility(contract.family, reason))
    return tuple(findings)


def bind_regime_conditioned_evaluation(
    decision: RegimeDecision, *, family: str, market: ResearchMarket, at: datetime,
    evaluation_plan: ResearchEvaluationPlanDefinition,
) -> RegimeConditionedEvaluation:
    """Bind the plan, frozen classifier, decision and exact research input digest."""
    if not isinstance(evaluation_plan, ResearchEvaluationPlanDefinition):
        raise StrategyFamilyEvaluationBindingError("RESEARCH_EVALUATION_PLAN_NOT_CANONICAL")
    expected = evaluation_plan.protocol["regime_analysis"].get("classifier_config_sha256")
    if not isinstance(expected, str):
        raise StrategyFamilyEvaluationBindingError("REGIME_CONFIG_PREDECLARATION_REQUIRED")
    blocker = _evidence_blocker(decision, market=market, at=at, expected_config_sha256=expected)
    if blocker is not None:
        raise StrategyFamilyEvaluationBindingError(blocker)
    regime = decision.regime
    input_sha256 = decision.input_sha256
    if regime is None or input_sha256 is None:
        raise StrategyFamilyEvaluationBindingError("REGIME_EVIDENCE_INCOMPLETE")
    binding = bind_strategy_family_evaluation(
        family=family, market=market, regime=regime, evaluation_plan=evaluation_plan,
    )
    decision_at, admitted_at = _utc(decision.as_of), _utc(at)
    evidence_hash = configuration_hash({
        "schema": "hope.research.regime-conditioned-evaluation.v1",
        "research_context_hash": binding.research_context_hash,
        "regime_input_sha256": input_sha256, "regime_config_sha256": expected,
        "decision_at": decision_at.isoformat(), "research_at": admitted_at.isoformat(),
    })
    return RegimeConditionedEvaluation(binding, decision_at, input_sha256, expected, evidence_hash)
