from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json

import pytest

from hope.application.experiments.config_hash import canonical_json
from hope.application.experiments.regime_hypotheses import HYPOTHESES, ResearchHypothesis
from hope.application.experiments.ranking_publication import (
    ranking_publication_receipt,
    verify_ranking_publication_receipt,
)
from hope.application.experiments.strategy_ranking import (
    RegimeRankingPolicy,
    rank_hypothesis_studies,
)
from hope.application.experiments.synthetic_hypothesis_study import HypothesisFoldResult, HypothesisStudyResult
from hope.domain.strategy_family import RESEARCH_CURRENCIES, ResearchMarket, ResearchRegime


START = datetime(2026, 1, 1, tzinfo=UTC)
SOURCE = "1" * 40
TESTED = "2" * 40


def _fold(index, *, result=".01", drawdown=".02", completed=2, pending=0, open_quantity="0", missing=0):
    return HypothesisFoldResult(
        START + index * timedelta(days=2), START + (index * 2 + 1) * timedelta(days=1),
        completed * 2, completed * 2, completed, pending, Decimal(open_quantity),
        Decimal(result), Decimal(result), Decimal(".01"), Decimal(drawdown), Decimal(result),
        Decimal("100"), completed, Decimal("1.2"), Decimal("1.1"), Decimal(".01"), missing,
    )


def _study(
    marker, *, returns=(".01", ".02"), drawdowns=(".02", ".03"),
    market=ResearchMarket.USA, hypothesis=ResearchHypothesis.BREAKOUT,
    sample_sufficient=True, pending=0, crossed_family=None,
):
    study_sha = marker * 64
    regime, family = HYPOTHESES[hypothesis]
    folds = tuple(
        _fold(index, result=value, drawdown=drawdowns[index], pending=pending)
        for index, value in enumerate(returns)
    )
    rows = []
    for fold in folds:
        measurements = {
            name: None if value is None else str(value)
            for name, value in asdict(fold).items()
            if name not in {"test_start", "test_end"}
        }
        rows.append({
            "start": fold.test_start.isoformat(), "end": fold.test_end.isoformat(),
            "trace": [], "bars_sha256": "f" * 64, "fills": [], "decisions": [],
            "measurements": measurements,
        })
    evidence = canonical_json({
        "schema": "hope.research.synthetic-hypothesis-evidence.v1",
        "market": market.value, "hypothesis": hypothesis.value,
        "regime": regime.value, "strategy_family": crossed_family or family,
        "study_sha256": study_sha,
        "minimum_completed_trades": 1 if sample_sufficient else sum(fold.completed_trades for fold in folds) + 1,
        "sample_sufficient": sample_sufficient, "folds": rows,
    })
    return HypothesisStudyResult(
        market, study_sha, sha256(evidence.encode()).hexdigest(), folds,
        sample_sufficient, evidence,
    )


def _policy(*studies, market=ResearchMarket.USA, regime=ResearchRegime.BULL_TREND):
    return RegimeRankingPolicy(
        market, regime, RESEARCH_CURRENCIES[market],
        tuple(sorted(study.study_sha256 for study in studies)), 2, 2,
    )


def test_ranking_prefers_robust_worst_fold_before_total_return_and_is_deterministic():
    volatile = _study("a", returns=(".08", "-.01"), drawdowns=(".01", ".08"))
    robust = _study("b", returns=(".02", ".02"), drawdowns=(".02", ".02"))
    policy = _policy(volatile, robust)

    result = rank_hypothesis_studies(policy, (volatile, robust), expected_policy_sha256=policy.digest)
    reversed_result = rank_hypothesis_studies(
        policy, (robust, volatile), expected_policy_sha256=policy.digest,
    )

    assert result == reversed_result
    assert [item.study_sha256 for item in result.candidates] == [robust.study_sha256, volatile.study_sha256]
    assert result.candidates[0].worst_fold_return == Decimal(".02")
    assert result.research_only is True
    assert not hasattr(result, "paper_enabled") and not hasattr(result, "live_enabled")


@pytest.mark.parametrize("market", list(ResearchMarket))
@pytest.mark.parametrize("hypothesis", list(ResearchHypothesis))
def test_ranking_preserves_each_market_and_all_four_regime_bindings(market, hypothesis):
    first = _study("a", market=market, hypothesis=hypothesis)
    second = _study("b", market=market, hypothesis=hypothesis, returns=(".02", ".03"))
    regime, family = HYPOTHESES[hypothesis]
    policy = _policy(first, second, market=market, regime=regime)

    result = rank_hypothesis_studies(
        policy, (first, second), expected_policy_sha256=policy.digest,
    )

    assert (result.market, result.regime, result.currency) == (
        market, regime, RESEARCH_CURRENCIES[market],
    )
    assert {candidate.hypothesis for candidate in result.candidates} == {hypothesis}
    assert {candidate.strategy_family for candidate in result.candidates} == {family}


def test_total_return_drawdown_and_digest_break_remaining_ties_transparently():
    lower_total = _study("a", returns=(".01", ".01"), drawdowns=(".01", ".01"))
    higher_total = _study("b", returns=(".01", ".02"), drawdowns=(".05", ".05"))
    policy = _policy(lower_total, higher_total)
    ranked = rank_hypothesis_studies(
        policy, (lower_total, higher_total), expected_policy_sha256=policy.digest,
    ).candidates
    assert [row.study_sha256 for row in ranked] == [higher_total.study_sha256, lower_total.study_sha256]


def test_ranking_refuses_incomplete_inventory_and_insufficient_samples():
    first = _study("a")
    insufficient = _study("b", sample_sufficient=False)
    policy = _policy(first, insufficient)
    with pytest.raises(ValueError, match="INCOMPLETE_INVENTORY"):
        rank_hypothesis_studies(policy, (first,), expected_policy_sha256=policy.digest)
    with pytest.raises(ValueError, match="SAMPLE_INSUFFICIENT"):
        rank_hypothesis_studies(policy, (first, insufficient), expected_policy_sha256=policy.digest)


def test_ranking_refuses_cross_market_currency_regime_and_window_comparisons():
    usa = _study("a")
    india = _study("b", market=ResearchMarket.INDIA)
    policy = RegimeRankingPolicy(
        ResearchMarket.USA, ResearchRegime.BULL_TREND, "USD",
        tuple(sorted((usa.study_sha256, india.study_sha256))), 2, 2,
    )
    with pytest.raises(ValueError, match="INCOMPARABLE_SCOPE"):
        rank_hypothesis_studies(policy, (usa, india), expected_policy_sha256=policy.digest)
    with pytest.raises(ValueError, match="CURRENCY_INVALID"):
        replace(policy, currency="INR")

    shifted = _study("b")
    shifted = replace(shifted, folds=(replace(shifted.folds[0], test_start=START + timedelta(hours=1)), *shifted.folds[1:]))
    shifted_payload = json.loads(shifted.evidence_json)
    shifted_payload["folds"][0]["start"] = shifted.folds[0].test_start.isoformat()
    shifted_evidence = canonical_json(shifted_payload)
    shifted = replace(shifted, evidence_json=shifted_evidence,
                      evidence_sha256=sha256(shifted_evidence.encode()).hexdigest())
    window_policy = _policy(usa, shifted)
    with pytest.raises(ValueError, match="INCOMPARABLE_WINDOWS"):
        rank_hypothesis_studies(window_policy, (usa, shifted), expected_policy_sha256=window_policy.digest)


def test_ranking_refuses_unsettled_folds_tampering_and_crossed_family_bindings():
    valid = _study("a")
    unsettled = _study("b", pending=1)
    policy = _policy(valid, unsettled)
    with pytest.raises(ValueError, match="UNSETTLED_OR_INVALID_FOLD"):
        rank_hypothesis_studies(policy, (valid, unsettled), expected_policy_sha256=policy.digest)

    tampered = replace(valid, evidence_json=valid.evidence_json + " ")
    with pytest.raises(ValueError, match="EVIDENCE_DIGEST_MISMATCH"):
        rank_hypothesis_studies(_policy(tampered, unsettled), (tampered, unsettled),
                                expected_policy_sha256=_policy(tampered, unsettled).digest)

    crossed = _study("b", crossed_family="SHORT_TERM_REVERSAL")
    crossed_policy = _policy(valid, crossed)
    with pytest.raises(ValueError, match="EVIDENCE_SCOPE_MISMATCH"):
        rank_hypothesis_studies(crossed_policy, (valid, crossed),
                                expected_policy_sha256=crossed_policy.digest)

    sample_payload = json.loads(valid.evidence_json)
    sample_payload["minimum_completed_trades"] = 100
    sample_evidence = canonical_json(sample_payload)
    false_sufficiency = replace(
        valid, evidence_json=sample_evidence,
        evidence_sha256=sha256(sample_evidence.encode()).hexdigest(),
    )
    sample_policy = _policy(false_sufficiency, unsettled)
    with pytest.raises(ValueError, match="EVIDENCE_SAMPLE_MISMATCH"):
        rank_hypothesis_studies(sample_policy, (false_sufficiency, unsettled),
                                expected_policy_sha256=sample_policy.digest)


def test_policy_must_be_predeclared_and_canonical():
    first, second = _study("a"), _study("b")
    policy = _policy(first, second)
    with pytest.raises(ValueError, match="PREDECLARATION_MISMATCH"):
        rank_hypothesis_studies(policy, (first, second), expected_policy_sha256="0" * 64)
    with pytest.raises(ValueError, match="STUDY_INVENTORY_INVALID"):
        replace(policy, expected_study_sha256s=tuple(reversed(policy.expected_study_sha256s)))


def test_ranking_publication_binds_canonical_policy_result_and_exact_commits():
    first = _study("a")
    second = _study("b", returns=(".02", ".03"))
    policy = _policy(first, second)
    result = rank_hypothesis_studies(
        policy, (first, second), expected_policy_sha256=policy.digest,
    )

    receipt = ranking_publication_receipt(
        policy, result, (first, second), source_commit=SOURCE, tested_commit=TESTED,
    )
    verified = verify_ranking_publication_receipt(
        receipt, source_commit=SOURCE, tested_commit=TESTED,
    )

    assert sha256(result.evidence_json.encode()).hexdigest() == result.evidence_sha256
    assert verified == json.loads(result.evidence_json)
    assert verified["research_only"] is True
    assert not ({"paper_enabled", "live_enabled", "execution_authorized"} & set(verified))


def test_ranking_publication_refuses_mutated_result_object_and_commit_aliases():
    first, second = _study("a"), _study("b")
    policy = _policy(first, second)
    result = rank_hypothesis_studies(
        policy, (first, second), expected_policy_sha256=policy.digest,
    )
    with pytest.raises(ValueError, match="BINDING_INVALID"):
        ranking_publication_receipt(
            policy, replace(result, evidence_json=result.evidence_json + " "), (first, second),
            source_commit=SOURCE, tested_commit=TESTED,
        )
    with pytest.raises(ValueError, match="IDENTITY_INVALID"):
        ranking_publication_receipt(
            policy, result, (first, second), source_commit="A" * 40, tested_commit=TESTED,
        )
    receipt = ranking_publication_receipt(
        policy, result, (first, second), source_commit=SOURCE, tested_commit=TESTED,
    )
    with pytest.raises(ValueError, match="BINDING_INVALID"):
        verify_ranking_publication_receipt(
            receipt + "\n", source_commit=SOURCE, tested_commit=TESTED,
        )


def _reverse_published_candidates(data):
    data["candidates"].reverse()
    for rank, row in enumerate(data["candidates"], start=1):
        row["rank"] = rank


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda data: data.update({"paper_enabled": False}), "BINDING_INVALID"),
        (lambda data: data["candidates"][0].update({"rank": 2}), "CANDIDATE_INVALID"),
        (lambda data: data["candidates"][0].update({"maximum_drawdown": "2"}), "CANDIDATE_INVALID"),
        (lambda data: data["candidates"][0].update({"hypothesis": "RSI2_REVERSAL"}), "CANDIDATE_INVALID"),
        (_reverse_published_candidates, "ORDER_INVALID"),
    ],
)
def test_ranking_publication_refuses_semantic_tampering_even_with_rehashed_result(change, reason):
    first, second = _study("a"), _study("b")
    policy = _policy(first, second)
    result = rank_hypothesis_studies(
        policy, (first, second), expected_policy_sha256=policy.digest,
    )
    receipt = json.loads(ranking_publication_receipt(
        policy, result, (first, second), source_commit=SOURCE, tested_commit=TESTED,
    ))
    result_data = json.loads(receipt["result"])
    change(result_data)
    receipt["result"] = canonical_json(result_data)
    receipt["result_sha256"] = sha256(receipt["result"].encode()).hexdigest()

    with pytest.raises(ValueError, match=reason):
        verify_ranking_publication_receipt(
            canonical_json(receipt), source_commit=SOURCE, tested_commit=TESTED,
        )


def test_ranking_publication_binds_ranked_metrics_to_embedded_study_bytes():
    first, second = _study("a"), _study("b")
    policy = _policy(first, second)
    result = rank_hypothesis_studies(
        policy, (first, second), expected_policy_sha256=policy.digest,
    )
    receipt = json.loads(ranking_publication_receipt(
        policy, result, (first, second), source_commit=SOURCE, tested_commit=TESTED,
    ))
    study = json.loads(receipt["studies"][0])
    study["folds"][0]["measurements"]["return_over_cash"] = ".99"
    receipt["studies"][0] = canonical_json(study)
    result_data = json.loads(receipt["result"])
    result_data["candidates"][0]["evidence_sha256"] = sha256(
        receipt["studies"][0].encode()
    ).hexdigest()
    receipt["result"] = canonical_json(result_data)
    receipt["result_sha256"] = sha256(receipt["result"].encode()).hexdigest()

    with pytest.raises(ValueError, match="STUDY_BINDING_INVALID"):
        verify_ranking_publication_receipt(
            canonical_json(receipt), source_commit=SOURCE, tested_commit=TESTED,
        )

    receipt = json.loads(ranking_publication_receipt(
        policy, result, (first, second), source_commit=SOURCE, tested_commit=TESTED,
    ))
    receipt["studies"].reverse()
    with pytest.raises(ValueError, match="INVENTORY_INVALID"):
        verify_ranking_publication_receipt(
            canonical_json(receipt), source_commit=SOURCE, tested_commit=TESTED,
        )
