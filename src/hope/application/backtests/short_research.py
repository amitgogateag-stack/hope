"""Synthetic short borrow, collateral and adverse-mark research calculations."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from uuid import UUID

from hope.domain.portfolio.ledger import PositionState
from hope.domain.strategy_family import ResearchMarket


@dataclass(frozen=True, slots=True)
class SyntheticBorrowTerms:
    market: ResearchMarket
    instrument_id: UUID
    evidence_available_at: datetime
    locate_expires_at: datetime
    available_quantity: Decimal
    annual_borrow_rate: Decimal
    initial_margin_rate: Decimal
    maintenance_margin_rate: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.market, ResearchMarket) or not isinstance(self.instrument_id, UUID):
            raise ValueError("SHORT_BORROW_SCOPE_INVALID")
        if _utc(self.evidence_available_at) >= _utc(self.locate_expires_at):
            raise ValueError("SHORT_BORROW_WINDOW_INVALID")
        fields = (self.available_quantity, self.annual_borrow_rate,
                  self.initial_margin_rate, self.maintenance_margin_rate)
        if any(not isinstance(value, Decimal) or not value.is_finite() or value < 0 for value in fields):
            raise ValueError("SHORT_BORROW_TERMS_INVALID")
        if not 0 < self.maintenance_margin_rate <= self.initial_margin_rate:
            raise ValueError("SHORT_BORROW_MARGIN_TERMS_INVALID")


@dataclass(frozen=True, slots=True)
class ShortEntryFeasibility:
    reason: str
    collateral_required: Decimal | None

    @property
    def feasible(self) -> bool:
        return self.reason == "SYNTHETIC_FEASIBLE"


@dataclass(frozen=True, slots=True)
class ShortStressResult:
    initial_notional: Decimal
    stressed_notional: Decimal
    mark_to_market_pnl: Decimal
    estimated_borrow_cost: Decimal
    remaining_equity: Decimal
    maintenance_required: Decimal
    maintenance_shortfall: Decimal


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("SHORT_RESEARCH_TIME_REQUIRES_TIMEZONE")
    return value.astimezone(UTC)


def _positive(quantity: Decimal, price: Decimal) -> None:
    if any(not isinstance(value, Decimal) or not value.is_finite() or value <= 0
           for value in (quantity, price)):
        raise ValueError("SHORT_RESEARCH_QUANTITY_OR_PRICE_INVALID")


def synthetic_borrow_charge(notional: Decimal, annual_rate: Decimal, elapsed: timedelta) -> Decimal:
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        days = Decimal(elapsed.days) + (
            Decimal(elapsed.seconds) + Decimal(elapsed.microseconds) / 1000000
        ) / 86400
        return notional * annual_rate * days / 365


def assess_synthetic_short_entry(
    terms: SyntheticBorrowTerms,
    *,
    market: ResearchMarket,
    instrument_id: UUID,
    decision_at: datetime,
    quantity: Decimal,
    price: Decimal,
    unencumbered_equity: Decimal,
    entry_cost: Decimal,
) -> ShortEntryFeasibility:
    """Check proposed entry using explicit synthetic terms and no credit for sale proceeds."""
    _positive(quantity, price)
    if any(not isinstance(value, Decimal) or not value.is_finite() or value < 0
           for value in (unencumbered_equity, entry_cost)):
        raise ValueError("SHORT_RESEARCH_EQUITY_OR_COST_INVALID")
    decision = _utc(decision_at)
    if market is not terms.market or instrument_id != terms.instrument_id:
        return ShortEntryFeasibility("BORROW_SCOPE_MISMATCH", None)
    if not _utc(terms.evidence_available_at) <= decision < _utc(terms.locate_expires_at):
        return ShortEntryFeasibility("BORROW_LOCATE_UNAVAILABLE", None)
    if quantity > terms.available_quantity:
        return ShortEntryFeasibility("INSUFFICIENT_BORROW_QUANTITY", None)
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        required = quantity * price * terms.initial_margin_rate + entry_cost
    if unencumbered_equity < required:
        return ShortEntryFeasibility("INSUFFICIENT_COLLATERAL", required)
    return ShortEntryFeasibility("SYNTHETIC_FEASIBLE", required)


def stress_synthetic_short(
    position: PositionState,
    terms: SyntheticBorrowTerms,
    *,
    market: ResearchMarket,
    entry_equity_after_commission: Decimal,
    stressed_mark: Decimal,
    holding_period: timedelta,
    exit_cost: Decimal,
) -> ShortStressResult:
    """Apply a mark shock and fixed entry-notional ACT/365 test borrow charge."""
    if market is not terms.market or position.instrument_id != terms.instrument_id:
        raise ValueError("SHORT_STRESS_SCOPE_MISMATCH")
    if position.quantity >= 0:
        raise ValueError("SHORT_STRESS_REQUIRES_SHORT_POSITION")
    quantity = -position.quantity
    _positive(quantity, position.average_price)
    _positive(quantity, stressed_mark)
    if (holding_period < timedelta(0) or not entry_equity_after_commission.is_finite()
            or not exit_cost.is_finite() or exit_cost < 0):
        raise ValueError("SHORT_STRESS_INPUT_INVALID")
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        initial = quantity * position.average_price
        stressed = quantity * stressed_mark
        pnl = initial - stressed
        borrow = synthetic_borrow_charge(initial, terms.annual_borrow_rate, holding_period)
        equity = entry_equity_after_commission + pnl - borrow - exit_cost
        maintenance = stressed * terms.maintenance_margin_rate
        return ShortStressResult(initial, stressed, pnl, borrow, equity, maintenance, max(Decimal(0), maintenance - equity))
