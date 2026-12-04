"""Bounded synthetic regime evidence for the authenticated dashboard."""

from __future__ import annotations

from datetime import UTC, datetime
from re import fullmatch
from typing import TYPE_CHECKING

from hope.api.dashboard_regime_portfolio import portfolio_at_decision, verify_portfolio_at_decision
from hope.application.experiments.strategy_family_eligibility import catalog_regime_eligibility
from hope.domain.strategy_family import ResearchMarket, ResearchRegime

if TYPE_CHECKING:
    from hope.application.experiments.market_regime import RegimeDecision
    from hope.application.experiments.regime_portfolio import RegimePortfolioObservation

SCHEMA = "hope.dashboard.synthetic-regimes.v1"
HISTORY_LIMIT = 12
LABELS = {item.value for item in ResearchRegime} | {"UNKNOWN"}
REASONS = {
    "AMBIGUOUS_FEATURES", "BENCHMARK_OR_BREADTH_UNAVAILABLE", "CALENDAR_UNAVAILABLE_AT_DECISION",
    "CERTIFIED_DATA_REFUSED", "CERTIFIED_DATA_UNAVAILABLE", "CERTIFIED_UNIVERSE_UNAVAILABLE",
    "INCOMPLETE_PANEL_COVERAGE", "INCONSISTENT_PANEL_COVERAGE", "INSUFFICIENT_SESSIONS",
    "INSTRUMENT_MARKET_MISMATCH", "INVALID_COMPLETED_SESSIONS", "INVALID_PANEL_IDENTITY",
    "INVALID_SESSION_TIME", "INVALID_SESSION_WINDOW", "OBSERVATION_UNAVAILABLE_AT_DECISION",
    "PERSISTENT_CLASSIFICATION", "SCOPE_PREDECLARATION_MISMATCH", "STALE_SESSION",
    "TRANSITION_PENDING", "UNIVERSE_MEMBERSHIP_CHANGED",
}


def synthetic_regime_projection(
    decisions: tuple[RegimeDecision, ...], *, portfolios: tuple[RegimePortfolioObservation, ...] = (),
) -> dict:
    by_market: dict[str, list[RegimeDecision]] = {market.value: [] for market in ResearchMarket}
    for decision in decisions:
        by_market[decision.market.value].append(decision)
    markets = {}
    for market, history in by_market.items():
        ordered = sorted(history, key=lambda decision: decision.as_of)
        history_items = [
            {
                "decision_at": decision.as_of.isoformat(), "label": decision.label, "reason": decision.reason,
                "disposition": decision.disposition, "config_sha256": decision.config_sha256,
                "input_sha256": decision.input_sha256,
                "session_end": decision.latest_session_end.isoformat() if decision.latest_session_end else None,
                "fresh_until": decision.fresh_until.isoformat() if decision.fresh_until else None,
            }
            for decision in ordered[-HISTORY_LIMIT:]
        ]
        markets[market] = {"freshness": "UNAVAILABLE", "history": history_items}
        if ordered:
            markets[market]["eligibility_at_decision"] = _eligibility(ordered[-1])
    seen = set()
    for portfolio in portfolios:
        market = portfolio.market.value
        if market in seen:
            raise ValueError("HOPE_DASHBOARD_PORTFOLIO_DUPLICATE_MARKET")
        seen.add(market)
        markets[market]["portfolio_at_decision"] = portfolio_at_decision(portfolio)
    return {"schema": SCHEMA, "markets": markets}


def verified_synthetic_regimes(value: object, *, generated: datetime, observed_at: datetime) -> dict:
    if not isinstance(value, dict) or set(value) != {"schema", "markets"} or value["schema"] != SCHEMA:
        raise ValueError("HOPE_DASHBOARD_REGIME_SCHEMA_INVALID")
    markets = value["markets"]
    if not isinstance(markets, dict) or set(markets) != {item.value for item in ResearchMarket}:
        raise ValueError("HOPE_DASHBOARD_REGIME_MARKETS_INVALID")
    result = {}
    for market in ResearchMarket:
        payload = markets[market.value]
        base_fields = {"freshness", "history"}
        if (not isinstance(payload, dict) or not base_fields <= set(payload)
                or not set(payload) <= base_fields | {"eligibility_at_decision", "portfolio_at_decision"}):
            raise ValueError("HOPE_DASHBOARD_REGIME_MARKET_INVALID")
        history = payload["history"]
        if not isinstance(history, list) or len(history) > HISTORY_LIMIT:
            raise ValueError("HOPE_DASHBOARD_REGIME_HISTORY_INVALID")
        clean = [_verify_entry(item, generated) for item in history]
        instants = [datetime.fromisoformat(item["decision_at"]) for item in clean]
        if instants != sorted(set(instants)):
            raise ValueError("HOPE_DASHBOARD_REGIME_HISTORY_ORDER_INVALID")
        if "eligibility_at_decision" in payload and (
            not clean or payload["eligibility_at_decision"] != _eligibility_for_row(market, clean[-1])
        ):
            raise ValueError("HOPE_DASHBOARD_REGIME_ELIGIBILITY_MISMATCH")
        portfolio = None
        if "portfolio_at_decision" in payload:
            if not clean:
                raise ValueError("HOPE_DASHBOARD_PORTFOLIO_DECISION_REQUIRED")
            portfolio = verify_portfolio_at_decision(payload["portfolio_at_decision"], market=market, decision=clean[-1])
        clean = [item for item in clean if datetime.fromisoformat(item["decision_at"]) <= observed_at]
        latest = clean[-1] if clean else None
        deadline = latest["fresh_until"] if latest else None
        freshness = "UNAVAILABLE"
        if deadline is not None:
            freshness = "CURRENT" if observed_at <= datetime.fromisoformat(deadline) else "STALE"
        elif latest is not None and latest["reason"] == "STALE_SESSION":
            freshness = "STALE"
        result[market.value] = {"freshness": freshness, "history": clean}
        if latest is not None and "eligibility_at_decision" in payload:
            result[market.value]["eligibility_at_decision"] = _eligibility_for_row(market, latest)
        if latest is not None and portfolio is not None and latest["decision_at"] == portfolio["as_of"]:
            result[market.value]["portfolio_at_decision"] = portfolio
    return {"schema": SCHEMA, "markets": result}


def _eligibility(decision: RegimeDecision) -> list[dict[str, str]]:
    from hope.application.experiments.regime_family_evaluation import regime_family_eligibility

    return [{"family": finding.family, "reason": finding.reason} for finding in regime_family_eligibility(
        decision, market=decision.market, at=decision.as_of, expected_config_sha256=decision.config_sha256,
    )]


def _eligibility_for_row(market: ResearchMarket, row: dict) -> list[dict[str, str]]:
    label = None if row["label"] == "UNKNOWN" else ResearchRegime(row["label"])
    return [{"family": finding.family, "reason": finding.reason}
            for finding in catalog_regime_eligibility(market, label)]


def _verify_entry(row: object, generated: datetime) -> dict:
    required = {"decision_at", "label", "reason", "disposition", "config_sha256",
                "input_sha256", "session_end", "fresh_until"}
    if not isinstance(row, dict) or set(row) != required:
        raise ValueError("HOPE_DASHBOARD_REGIME_ENTRY_INVALID")
    label, reason = row["label"], row["reason"]
    if not isinstance(label, str) or label not in LABELS or not isinstance(reason, str) or reason not in REASONS:
        raise ValueError("HOPE_DASHBOARD_REGIME_LABEL_INVALID")
    classified = label != "UNKNOWN"
    if (classified != (reason == "PERSISTENT_CLASSIFICATION")
            or row["disposition"] != ("RESEARCH_ONLY" if classified else "NO_TRADE")):
        raise ValueError("HOPE_DASHBOARD_REGIME_DISPOSITION_INVALID")
    decision = _timestamp(row["decision_at"])
    if decision > generated:
        raise ValueError("HOPE_DASHBOARD_REGIME_FUTURE_DECISION")
    _digest(row["config_sha256"])
    evidence = row["input_sha256"]
    session = deadline = None
    if evidence is not None:
        _digest(evidence)
        session = _timestamp(row["session_end"])
        deadline = _timestamp(row["fresh_until"])
        if not session <= decision <= deadline or session >= deadline:
            raise ValueError("HOPE_DASHBOARD_REGIME_FRESHNESS_INVALID")
    elif classified or row["session_end"] is not None or row["fresh_until"] is not None:
        raise ValueError("HOPE_DASHBOARD_REGIME_EVIDENCE_REQUIRED")
    return dict(row, decision_at=decision.isoformat(),
                session_end=session.isoformat() if session else None,
                fresh_until=deadline.isoformat() if deadline else None)


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("HOPE_DASHBOARD_REGIME_TIMESTAMP_INVALID")
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("HOPE_DASHBOARD_REGIME_TIMESTAMP_INVALID")
    return stamp.astimezone(UTC)


def _digest(value: object) -> None:
    if not isinstance(value, str) or not fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("HOPE_DASHBOARD_REGIME_DIGEST_INVALID")
