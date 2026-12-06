"""Project bounded additional metrics from the same disposable database."""

import json
import os
import re
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from hope.application.backtests.evidence import read_backtest_result_projection
from hope.application.experiments.research_runs import research_result_fingerprint

EQUITY_POINT_LIMIT = 32


def equity_curve(valuations):
    count = len(valuations)
    points = min(EQUITY_POINT_LIMIT, count)
    indices = range(count) if count <= points else (i * (count - 1) // (points - 1) for i in range(points))
    return {"valuation_count": count, "points": [[valuations[i]["as_of"], valuations[i]["equity"]] for i in indices]}


def pytest_runtest_setup(item):
    module = item.module
    if module.__name__ != "test_synthetic_research_chain_postgres":
        return
    refresh = module.refresh_once

    def observe(output, status, database_url, **kwargs):
        published = refresh(output, status, database_url, **kwargs)
        if not published:
            return False
        snapshot = json.loads(output.read_bytes())
        if snapshot["research"]["run_count"] == 2:
            item.stored_research = read_metrics(database_url, kwargs["expected_database"])
        return True

    item.runtime_refresh = refresh
    module.refresh_once = observe


def pytest_runtest_teardown(item):
    if not hasattr(item, "runtime_refresh"):
        return
    item.module.refresh_once = item.runtime_refresh
    if not hasattr(item, "stored_research"):
        return
    market = item.callspec.params["market"].value
    scenario = item.callspec.params["scenario"]
    directory = Path(os.environ["HOPE_SYNTHETIC_RECEIPT_DIR"])
    metrics = directory.parent / "metrics"
    metrics.mkdir(exist_ok=True)
    target = metrics / f"SYNTHETIC_LAB_{market}_{scenario}.json"
    target.write_text(json.dumps(item.stored_research, sort_keys=True, separators=(",", ":")) + "\n",
                      encoding="utf-8")


def read_metrics(database_url, expected):
    url = make_url(database_url)
    if url.database != expected or not re.fullmatch(r"hope_lab_chain_[0-9a-f]{32}", expected):
        raise ValueError("disposable metrics identity mismatch")
    engine = create_engine(url, connect_args={"connect_timeout": 4})
    try:
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            actual = connection.execute(text("SELECT current_database()")).scalar_one()
            if actual != expected:
                raise ValueError("disposable metrics identity mismatch")
            row = connection.execute(text("""
                SELECT r.as_of, e.created_at, e.result_fingerprint, e.canonical_result
                FROM research_run_evidence e
                JOIN research_runs r USING(research_run_id)
                JOIN experiment_variants v ON v.variant_experiment_id = r.experiment_id
            """)).one()
            outcome = connection.execute(text("SELECT outcome, reason_code FROM paper_certified_outcomes")).one()
    finally:
        engine.dispose()
    canonical, digest = research_result_fingerprint(row.canonical_result)
    if digest != row.result_fingerprint:
        raise ValueError("stored synthetic backtest fingerprint mismatch")
    projection = canonical["backtest"]
    trade = read_backtest_result_projection(projection).trade_metrics
    created = projection["result"]
    valuation = created["valuations"][-1] if created["valuations"] else {}
    return {
        "canonical_result": canonical,
        "research_evidence_recorded_at": row.created_at.isoformat(),
        "point_in_time_as_of": row.as_of.isoformat(),
        "result_fingerprint": row.result_fingerprint,
        "max_drawdown": created["metrics"]["max_drawdown"],
        "total_return": created["metrics"]["total_return"],
        "backtest_realized_pnl": valuation.get("realized_pnl"),
        "backtest_unrealized_pnl": valuation.get("unrealized_pnl"),
        "backtest_commissions": valuation.get("commissions"),
        "equity_curve": equity_curve(created["valuations"]),
        "trade_analytics": {
            "completed_trades": trade.completed_trades,
            "gross_profit": str(trade.gross_profit),
            "gross_loss": str(trade.gross_loss),
            "net_profit": str(trade.net_profit),
            "net_loss": str(trade.net_loss),
            "net_profit_factor": None if trade.net_profit_factor is None else str(trade.net_profit_factor),
            "turnover": str(trade.turnover),
        },
        "unfilled_orders": len(created["unfilled_order_ids"]),
        "simulated_outcome": outcome.outcome,
        "simulated_reason": outcome.reason_code if re.fullmatch("[A-Z_]{1,60}", outcome.reason_code or "") else None,
    }
