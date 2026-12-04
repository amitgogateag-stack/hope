"""Chronological research checks for a frozen regime configuration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import pairwise

from hope.application.experiments.config_hash import configuration_hash
from hope.application.experiments.market_regime import RegimeConfig, RegimePanel, _utc, classify_regime
from hope.domain.market_data.models import MarketBar
from hope.domain.strategy_family import ResearchMarket, ResearchRegime

SCHEMA = "hope.research.regime-holdout.v1"


@dataclass(frozen=True, slots=True)
class RegimeHoldout:
    market: ResearchMarket
    benchmark: str
    config: RegimeConfig
    frozen_at: datetime
    endpoints: tuple[tuple[datetime, datetime], ...]
    neutral_return_band: Decimal
    minimum_scored: int

    def __post_init__(self) -> None:
        frozen_at = _utc(self.frozen_at)
        endpoints = tuple((_utc(decision), _utc(outcome)) for decision, outcome in self.endpoints)
        if not endpoints or any(not frozen_at < decision < outcome for decision, outcome in endpoints):
            raise ValueError("REGIME_HOLDOUT_INVALID_WINDOWS")
        if any(left[1] > right[0] for left, right in pairwise(endpoints)):
            raise ValueError("REGIME_HOLDOUT_OVERLAPPING_WINDOWS")
        if not self.benchmark or self.benchmark != self.benchmark.strip():
            raise ValueError("REGIME_HOLDOUT_INVALID_BENCHMARK")
        if (not self.neutral_return_band.is_finite()
                or not Decimal(0) < self.neutral_return_band < Decimal(1)):
            raise ValueError("REGIME_HOLDOUT_INVALID_RETURN_BAND")
        if type(self.minimum_scored) is not int or not 1 <= self.minimum_scored <= len(endpoints):
            raise ValueError("REGIME_HOLDOUT_INVALID_SAMPLE_MINIMUM")
        object.__setattr__(self, "frozen_at", frozen_at)
        object.__setattr__(self, "endpoints", endpoints)

    @property
    def digest(self) -> str:
        return configuration_hash({
            "schema": SCHEMA, "market": self.market.value, "benchmark": self.benchmark,
            "config_sha256": self.config.digest, "frozen_at": self.frozen_at.isoformat(),
            "endpoints": [[decision.isoformat(), outcome.isoformat()] for decision, outcome in self.endpoints],
            "neutral_return_band": str(self.neutral_return_band),
            "minimum_scored": self.minimum_scored,
        })


@dataclass(frozen=True, slots=True)
class HoldoutObservation:
    panel: RegimePanel
    outcome_bar: MarketBar | None


@dataclass(frozen=True, slots=True)
class HoldoutResult:
    market: ResearchMarket
    protocol_sha256: str
    evidence_sha256: str
    scheduled: int
    classified: int
    mature: int
    scored: int
    agreed: int
    agreement_by_regime: tuple[tuple[ResearchRegime, int, int], ...]
    sample_sufficient: bool


def evaluate_regime_holdout(
    protocol: RegimeHoldout,
    observations: tuple[HoldoutObservation, ...],
    *,
    expected_protocol_sha256: str,
    evaluated_at: datetime,
) -> HoldoutResult:
    """Measure forward return agreement, separately from contemporaneous labels."""
    cutoff = _utc(evaluated_at)
    if protocol.digest != expected_protocol_sha256:
        raise ValueError("REGIME_HOLDOUT_PROTOCOL_MISMATCH")
    if len(observations) != len(protocol.endpoints):
        raise ValueError("REGIME_HOLDOUT_INCOMPLETE_INVENTORY")
    if cutoff < protocol.endpoints[-1][0]:
        raise ValueError("REGIME_HOLDOUT_EVALUATION_PRECEDES_FINAL_DECISION")
    if any(item.panel.market is not protocol.market or item.panel.benchmark != protocol.benchmark
           for item in observations):
        raise ValueError("REGIME_HOLDOUT_SCOPE_MISMATCH")

    classified = mature = scored = agreed = 0
    evidence: list[dict[str, object]] = []
    counts = {regime: [0, 0] for regime in ResearchRegime}
    for (decision_time, outcome_end), item in zip(protocol.endpoints, observations, strict=True):
        decision = classify_regime(item.panel, as_of=decision_time, config=protocol.config)
        classified += decision.regime is not None
        row: dict[str, object] = {
            "decision": decision_time.isoformat(), "outcome_end": outcome_end.isoformat(),
            "input_sha256": decision.input_sha256, "regime": decision.label, "reason": decision.reason,
        }
        evidence.append(row)
        outcome = item.outcome_bar
        if outcome is None:
            continue
        if outcome.instrument_id != protocol.benchmark or _utc(outcome.event_time) != outcome_end:
            raise ValueError("REGIME_HOLDOUT_OUTCOME_IDENTITY_MISMATCH")
        clocks = (outcome.available_time, outcome.ingestion_time, outcome.effective_time)
        if outcome_end > cutoff or any(value is not None and _utc(value) > cutoff for value in clocks):
            continue
        mature += 1
        row["outcome_sha256"] = configuration_hash(outcome.model_dump(mode="json"))
        if decision.regime is None:
            continue
        latest_close = _utc(item.panel.completed_session_ends[-1])
        baseline = next(bar for bar in item.panel.bars if bar.instrument_id == protocol.benchmark
                        and _utc(bar.event_time) == latest_close)
        with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
            forward_return = outcome.close / baseline.close - 1
        band = protocol.neutral_return_band
        if decision.regime is ResearchRegime.BEAR_TREND:
            agreement = forward_return < -band
        elif decision.regime is ResearchRegime.SIDEWAYS:
            agreement = abs(forward_return) <= band
        else:
            agreement = forward_return > band
        scored += 1
        agreed += agreement
        counts[decision.regime][0] += 1
        counts[decision.regime][1] += agreement
        row.update(forward_return=str(forward_return), agrees=agreement)

    evidence_hash = configuration_hash({
        "protocol_sha256": protocol.digest, "evaluated_at": cutoff.isoformat(), "observations": evidence,
    })
    return HoldoutResult(
        protocol.market, protocol.digest, evidence_hash, len(observations), classified, mature,
        scored, agreed, tuple((regime, values[0], values[1]) for regime, values in counts.items()),
        scored >= protocol.minimum_scored,
    )
