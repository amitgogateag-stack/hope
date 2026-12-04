"""Validate bounded aggregate portfolio evidence at one synthetic regime decision."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, localcontext
from re import fullmatch
from typing import TYPE_CHECKING, Literal, overload

from hope.domain.strategy_family import RESEARCH_CURRENCIES, ResearchMarket

if TYPE_CHECKING:
    from hope.application.experiments.regime_portfolio import RegimePortfolioObservation

FIELDS = (
    "long_gross_exposure", "short_gross_exposure", "net_exposure", "gross_to_equity",
    "cash_to_equity", "drawdown", "max_exit_bars_at_observed_volume",
)
VALUATION_FIELDS = ("cash", "equity", "total_pnl", "commissions", "realized_pnl", "unrealized_pnl")


def portfolio_at_decision(observation: RegimePortfolioObservation) -> dict:
    valuation = observation.valuation
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        gross_pnl = valuation.realized_pnl + valuation.unrealized_pnl
    return {
        "as_of": valuation.as_of.isoformat(), "currency": observation.currency,
        "scope_sha256": observation.scope_sha256, "regime_input_sha256": observation.regime_input_sha256,
        **{field: _wire(getattr(observation, field)) for field in FIELDS},
        **{field: str(getattr(valuation, field)) for field in VALUATION_FIELDS},
        "gross_pnl": str(gross_pnl),
        "sectors": [
            {"sector": sector.sector, "long_exposure": str(sector.long_exposure),
             "short_exposure": str(sector.short_exposure)}
            for sector in observation.sectors
        ],
    }


def _wire(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


@overload
def _decimal(value: object, *, optional: Literal[False] = False) -> Decimal: ...


@overload
def _decimal(value: object, *, optional: Literal[True]) -> Decimal | None: ...


def _decimal(value: object, *, optional: bool = False) -> Decimal | None:
    if optional and value is None:
        return None
    if (not isinstance(value, str) or not 1 <= len(value) <= 64
            or not fullmatch(r"-?\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?", value)):
        raise ValueError("HOPE_DASHBOARD_PORTFOLIO_NUMBER_INVALID")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("HOPE_DASHBOARD_PORTFOLIO_NUMBER_INVALID") from error
    if not number.is_finite() or not -100 <= number.adjusted() <= 100:
        raise ValueError("HOPE_DASHBOARD_PORTFOLIO_NUMBER_INVALID")
    return number


def verify_portfolio_at_decision(value: object, *, market: ResearchMarket, decision: dict) -> dict:
    keys = {"as_of", "currency", "scope_sha256", "regime_input_sha256", "sectors", "gross_pnl", *FIELDS, *VALUATION_FIELDS}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("HOPE_DASHBOARD_PORTFOLIO_FIELDS_INVALID")
    scope = value["scope_sha256"]
    raw_as_of = value["as_of"]
    if (value["currency"] != RESEARCH_CURRENCIES[market] or not isinstance(scope, str)
            or not fullmatch(r"[a-f0-9]{64}", scope)
            or value["regime_input_sha256"] != decision["input_sha256"]
            or not isinstance(raw_as_of, str)
            or datetime.fromisoformat(raw_as_of) != datetime.fromisoformat(decision["decision_at"])):
        raise ValueError("HOPE_DASHBOARD_PORTFOLIO_IDENTITY_MISMATCH")
    longs, shorts, net = (_decimal(value[key]) for key in FIELDS[:3])
    cash, equity, pnl, commissions, realized, unrealized = (_decimal(value[key]) for key in VALUATION_FIELDS)
    use, cash_share, exit_bars = (_decimal(value[key], optional=True) for key in
                                 ("gross_to_equity", "cash_to_equity", "max_exit_bars_at_observed_volume"))
    drawdown = _decimal(value["drawdown"])
    gross_pnl = _decimal(value["gross_pnl"])

    sectors = value["sectors"]
    if not isinstance(sectors, list) or len(sectors) > 24:
        raise ValueError("HOPE_DASHBOARD_PORTFOLIO_SECTORS_INVALID")
    groups = []
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        sector_longs = sector_shorts = Decimal(0)
        for group in sectors:
            if not isinstance(group, dict) or set(group) != {"sector", "long_exposure", "short_exposure"}:
                raise ValueError("HOPE_DASHBOARD_PORTFOLIO_SECTOR_INVALID")
            name = group["sector"]
            if not isinstance(name, str) or not fullmatch(r"[A-Z][A-Z_]{0,31}", name):
                raise ValueError("HOPE_DASHBOARD_PORTFOLIO_SECTOR_INVALID")
            long, short = _decimal(group["long_exposure"]), _decimal(group["short_exposure"])
            if min(long, short) < 0 or long + short <= 0:
                raise ValueError("HOPE_DASHBOARD_PORTFOLIO_SECTOR_INVALID")
            sector_longs += long
            sector_shorts += short
            groups.append(name)
        if (groups != sorted(set(groups)) or min(longs, shorts, commissions, drawdown) < 0
                or (exit_bars is not None and exit_bars < 0) or (sector_longs, sector_shorts) != (longs, shorts)
                or net != longs - shorts or equity != cash + net or gross_pnl != realized + unrealized
                or pnl != gross_pnl - commissions
                or use != ((longs + shorts) / equity if equity > 0 else None)
                or cash_share != (cash / equity if equity > 0 else None)):
            raise ValueError("HOPE_DASHBOARD_PORTFOLIO_RECONCILIATION_FAILED")
    return value
