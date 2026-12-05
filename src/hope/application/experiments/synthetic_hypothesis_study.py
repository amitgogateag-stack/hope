"""Costed chronological holdouts for predeclared synthetic strategy research."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from itertools import pairwise
from re import fullmatch
from uuid import NAMESPACE_URL, uuid5

from hope.application.backtests.analytics import calculate_metrics
from hope.application.backtests.engine import DeterministicBacktest, RiskFn
from hope.application.experiments.config_hash import canonical_json, configuration_hash
from hope.application.experiments.market_regime import RegimeDecision, _utc
from hope.application.experiments.regime_hypotheses import HYPOTHESES, HypothesisPlan, evaluate_regime_hypothesis
from hope.application.market_data.calendar import MarketSessionCalendar
from hope.application.market_data.session_vwap import session_volume_profile, session_vwap
from hope.domain.execution.models import OrderSide
from hope.domain.execution.simulator import CostModel
from hope.domain.market_data.models import MarketBar
from hope.domain.signal.models import Signal, SignalType
from hope.domain.strategy_family import ResearchMarket


@dataclass(frozen=True, slots=True)
class HypothesisFold:
    warmup_start: datetime
    test_start: datetime
    test_end: datetime


@dataclass(frozen=True, slots=True)
class SessionVolumeEntryFilter:
    bucket_width: Decimal
    maximum_vwap_extension: Decimal

    def __post_init__(self) -> None:
        if (not self.bucket_width.is_finite() or self.bucket_width <= 0
                or not self.maximum_vwap_extension.is_finite() or self.maximum_vwap_extension < 0):
            raise ValueError("HYPOTHESIS_STUDY_VOLUME_FILTER_INVALID")


@dataclass(frozen=True, slots=True)
class HypothesisStudyPlan:
    hypothesis: HypothesisPlan
    config_frozen_at: datetime
    folds: tuple[HypothesisFold, ...]
    initial_cash: Decimal
    costs: CostModel
    participation: Decimal
    entry_latency: timedelta
    minimum_hold: timedelta
    expected_interval: timedelta
    minimum_completed_trades: int
    risk_policy_sha256: str
    calendar: MarketSessionCalendar
    volume_entry_filter: SessionVolumeEntryFilter | None = None

    def __post_init__(self) -> None:
        frozen = _utc(self.config_frozen_at)
        if not self.folds or any(not _utc(fold.warmup_start) < _utc(fold.test_start) < _utc(fold.test_end)
                                 or frozen >= _utc(fold.test_start) for fold in self.folds):
            raise ValueError("HYPOTHESIS_STUDY_INVALID_WINDOWS")
        if any(_utc(left.test_end) > _utc(right.test_start) for left, right in pairwise(self.folds)):
            raise ValueError("HYPOTHESIS_STUDY_OVERLAPPING_HOLDOUTS")
        if (type(self.minimum_completed_trades) is not int or self.minimum_completed_trades < 1
                or self.minimum_hold <= timedelta(0) or self.entry_latency < timedelta(0)
                or self.expected_interval <= timedelta(0)):
            raise ValueError("HYPOTHESIS_STUDY_POLICY_INVALID")
        if (not self.initial_cash.is_finite() or self.initial_cash <= 0
                or not self.participation.is_finite() or not 0 < self.participation <= 1
                or not fullmatch(r"[a-f0-9]{64}", self.risk_policy_sha256)):
            raise ValueError("HYPOTHESIS_STUDY_CAPITAL_OR_RISK_INVALID")

    @property
    def digest(self) -> str:
        return configuration_hash({
            "schema": "hope.research.synthetic-hypothesis-study.v1",
            "hypothesis_sha256": self.hypothesis.digest,
            "config_frozen_at": _utc(self.config_frozen_at).isoformat(),
            "folds": [[_utc(value).isoformat() for value in (fold.warmup_start, fold.test_start, fold.test_end)]
                      for fold in self.folds],
            "initial_cash": str(self.initial_cash), "cost_version": self.costs.version,
            "commission_rate": str(self.costs.commission_rate), "slippage_bps": str(self.costs.slippage_bps),
            "participation": str(self.participation), "entry_latency": str(self.entry_latency),
            "minimum_hold": str(self.minimum_hold), "expected_interval": str(self.expected_interval),
            "minimum_completed_trades": self.minimum_completed_trades, "risk_policy_sha256": self.risk_policy_sha256,
            "sessions": [[start.isoformat(), end.isoformat()] for start, end in self.calendar.sessions],
            **({"volume_entry_filter": {
                "bucket_width": str(self.volume_entry_filter.bucket_width),
                "maximum_vwap_extension": str(self.volume_entry_filter.maximum_vwap_extension),
            }} if self.volume_entry_filter is not None else {}),
        })


@dataclass(frozen=True, slots=True)
class HypothesisFoldResult:
    test_start: datetime
    test_end: datetime
    decisions: int
    fills: int
    completed_trades: int
    pending_orders: int
    open_quantity: Decimal
    gross_pnl: Decimal
    net_pnl: Decimal
    commissions: Decimal
    drawdown: Decimal
    return_over_cash: Decimal
    peak_gross_exposure: Decimal
    matched_trade_lots: int
    gross_profit_factor: Decimal | None
    net_profit_factor: Decimal | None
    executed_slippage: Decimal
    missing_regime_decisions: int


@dataclass(frozen=True, slots=True)
class HypothesisStudyResult:
    market: ResearchMarket
    study_sha256: str
    evidence_sha256: str
    folds: tuple[HypothesisFoldResult, ...]
    sample_sufficient: bool
    evidence_json: str = field(repr=False)


def _volume_entry_evidence(
    policy: SessionVolumeEntryFilter,
    bars: tuple[MarketBar, ...],
    clock: datetime,
    calendar: MarketSessionCalendar,
    interval: timedelta,
) -> tuple[str, dict[str, str] | None]:
    for start, end in calendar.sessions:
        if start <= clock < end:
            break
    else:
        return "VOLUME_FILTER_UNAVAILABLE", None
    options = dict(session_open=start, session_close=end, as_of=clock,
                   interval=interval, max_staleness=interval)
    try:
        vwap = session_vwap(bars, **options)
        profile = session_volume_profile(bars, bucket_width=policy.bucket_width, **options)
    except ValueError:
        return "VOLUME_FILTER_UNAVAILABLE", None
    if vwap.estimated_vwap is None or profile.point_of_control is None:
        return "VOLUME_FILTER_UNAVAILABLE", None

    opened = vwap.latest_bar_close - interval
    close = next(bar.close for bar in bars if _utc(bar.event_time) == opened)
    reference = Fraction(vwap.estimated_vwap)
    within_vwap = reference <= Fraction(close) <= reference * (1 + Fraction(policy.maximum_vwap_extension))
    above_control = Fraction(close) >= profile.point_of_control * Fraction(policy.bucket_width)
    evidence = {"latest_bar_close": vwap.latest_bar_close.isoformat(), "close": str(close),
                "estimated_vwap": str(vwap.estimated_vwap), "point_of_control": str(profile.point_of_control)}
    return ("VOLUME_FILTER_MATCHED" if within_vwap and above_control else "VOLUME_FILTER_REJECTED"), evidence


def run_synthetic_hypothesis_study(
    plan: HypothesisStudyPlan,
    bars: tuple[MarketBar, ...],
    decisions: tuple[RegimeDecision, ...],
    risk: RiskFn,
    *,
    expected_study_sha256: str,
) -> HypothesisStudyResult:
    """Run isolated folds with unchanged strategy settings and explicit trading costs."""
    if plan.digest != expected_study_sha256:
        raise ValueError("HYPOTHESIS_STUDY_PREDECLARATION_MISMATCH")
    regime_by_clock = {_utc(item.as_of): item for item in decisions}
    if len(regime_by_clock) != len(decisions) or any(item.market is not plan.hypothesis.market for item in decisions):
        raise ValueError("HYPOTHESIS_STUDY_REGIME_INVENTORY_INVALID")
    instruments = {str(plan.hypothesis.instrument_id)}
    if plan.hypothesis.benchmark_id is not None:
        instruments.add(str(plan.hypothesis.benchmark_id))
    results = []
    evidence = []
    for fold in plan.folds:
        warmup, start, end = map(_utc, (fold.warmup_start, fold.test_start, fold.test_end))
        fold_bars = tuple(bar for bar in bars if bar.instrument_id in instruments and warmup <= _utc(bar.event_time) < end
                          and all(value is None or _utc(value) < end for value in
                                  (bar.available_time, bar.effective_time, bar.ingestion_time)))
        expected = plan.calendar.expected_times(warmup, end, plan.expected_interval)
        observed = {(bar.instrument_id, _utc(bar.event_time)) for bar in fold_bars}
        if len(observed) != len(fold_bars):
            raise ValueError("HYPOTHESIS_STUDY_DUPLICATE_HOLDOUT_OBSERVATION")
        if not any(stamp >= start for stamp in expected) or observed != {(key, stamp) for key in instruments for stamp in expected}:
            raise ValueError("HYPOTHESIS_STUDY_HOLDOUT_DATA_UNAVAILABLE")
        position_seen = None
        trace = []

        def strategy(context, portfolio, pending):
            nonlocal position_seen
            clock = _utc(context.as_of)
            target = plan.hypothesis.instrument_id
            selected = context.for_instrument(str(target))
            if clock < start or not selected or _utc(selected[-1].event_time) != clock or target in pending:
                return None
            position = portfolio.positions.get(target)
            if position is not None and position.quantity > 0:
                position_seen = position_seen or clock
                if clock - position_seen < plan.minimum_hold:
                    return None
                exit_hash = configuration_hash({
                    "study": plan.digest, "hold_started": position_seen.isoformat(), "clock": clock.isoformat(),
                    "quantity": str(position.quantity), "bar": selected[-1].model_dump(mode="json"),
                })
                return Signal(signal_id=uuid5(NAMESPACE_URL, f"hope:synthetic-holdout-exit:{exit_hash}"),
                              instrument_id=target, strategy_version=f"RESEARCH_{plan.hypothesis.hypothesis.value}_V1",
                              decision_time=clock, signal_type=SignalType.EXIT,
                              conviction=plan.hypothesis.simulated_conviction, inputs_hash=exit_hash)
            position_seen = None
            decision = regime_by_clock.get(clock)
            if decision is None:
                trace.append({"at": clock.isoformat(), "reason": "REGIME_DECISION_UNAVAILABLE",
                              "input_sha256": None})
                return None
            signal = evaluate_regime_hypothesis(plan.hypothesis, context, decision, expected_plan_sha256=plan.hypothesis.digest)
            entry = signal.backtest_signal
            policy = plan.volume_entry_filter
            if entry is not None and policy is not None:
                reason, features = _volume_entry_evidence(policy, selected, clock, plan.calendar, plan.expected_interval)
                digest = configuration_hash({"study": plan.digest, "signal": signal.input_sha256,
                                             "features": features, "reason": reason})
                trace.append({"at": clock.isoformat(), "reason": reason, "input_sha256": digest,
                              "volume_features": features})
                if reason != "VOLUME_FILTER_MATCHED":
                    return None
                return entry.model_copy(update={"inputs_hash": digest,
                                                "signal_id": uuid5(NAMESPACE_URL, f"hope:volume-entry:{digest}")})
            trace.append({"at": clock.isoformat(), "reason": signal.reason, "input_sha256": signal.input_sha256})
            return entry

        simulation = DeterministicBacktest(
            plan.initial_cash, plan.costs, execution_latency=plan.entry_latency,
            max_volume_participation=plan.participation,
        ).run(fold_bars, None, risk, OrderSide.BUY, portfolio_strategy=strategy,
              expected_instrument_ids=tuple(sorted(instruments)), expected_interval=plan.expected_interval,
              session_calendar=plan.calendar)
        warmup_marks = tuple(value for value in simulation.valuations if _utc(value.as_of) < start)
        test_marks = tuple(value for value in simulation.valuations if _utc(value.as_of) >= start)
        if warmup_marks:
            test_marks = (warmup_marks[-1], *test_marks)
        metrics = calculate_metrics(test_marks)
        fills = tuple(event.result.fill for event in simulation.events if event.result.fill is not None)
        running_quantity = Decimal(0)
        completed = 0
        for event in simulation.events:
            next_quantity = event.result.portfolio_state.positions[plan.hypothesis.instrument_id].quantity
            completed += running_quantity > 0 and next_quantity == 0
            running_quantity = next_quantity
        quantity = sum((position.quantity for position in simulation.final_state.positions.values()), Decimal(0))
        final = test_marks[-1]
        trades = simulation.trade_metrics
        result = HypothesisFoldResult(start, end, len(simulation.decisions), len(fills), completed,
                                      len(simulation.unfilled_order_ids), quantity,
                                      final.realized_pnl + final.unrealized_pnl, metrics.total_pnl, final.commissions,
                                      metrics.max_drawdown, metrics.total_return,
                                      max(abs(value.market_value) for value in test_marks),
                                      matched_trade_lots=trades.completed_trades,
                                      gross_profit_factor=trades.profit_factor if trades.gross_loss else None,
                                      net_profit_factor=trades.net_profit_factor,
                                      executed_slippage=trades.total_slippage,
                                      missing_regime_decisions=sum(
                                          row["reason"] == "REGIME_DECISION_UNAVAILABLE" for row in trace
                                      ))
        results.append(result)
        evidence.append({
            "start": start.isoformat(), "end": end.isoformat(), "trace": trace,
            "bars_sha256": configuration_hash([
                bar.model_dump(mode="json")
                for bar in sorted(fold_bars, key=lambda item: (item.instrument_id, _utc(item.event_time)))
            ]),
            "fills": [{"id": str(fill.fill_id), "price": str(fill.price), "quantity": str(fill.quantity),
                       "commission": str(fill.commission), "slippage": str(fill.slippage),
                       "at": _utc(fill.fill_time).isoformat() if fill.fill_time else None} for fill in fills],
            "decisions": [{"input_sha256": decision.signal.inputs_hash,
                           "risk": decision.risk.model_dump(mode="json")} for decision in simulation.decisions],
            "measurements": {name: None if value is None else str(value)
                             for name, value in asdict(result).items() if name not in ("test_start", "test_end")},
        })

    sufficient = sum(result.completed_trades for result in results) >= plan.minimum_completed_trades
    hypothesis = plan.hypothesis.hypothesis
    regime, family = HYPOTHESES[hypothesis]
    evidence_json = canonical_json({
        "schema": "hope.research.synthetic-hypothesis-evidence.v1",
        "market": plan.hypothesis.market.value,
        "hypothesis": hypothesis.value,
        "regime": regime.value,
        "strategy_family": family,
        "study_sha256": plan.digest,
        "minimum_completed_trades": plan.minimum_completed_trades,
        "sample_sufficient": sufficient,
        "folds": evidence,
    })
    result_sha256 = sha256(evidence_json.encode("utf-8")).hexdigest()
    return HypothesisStudyResult(plan.hypothesis.market, plan.digest, result_sha256, tuple(results), sufficient, evidence_json)
