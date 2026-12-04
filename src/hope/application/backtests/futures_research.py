"""Contract-specific mark-to-market and roll research with synthetic data."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from enum import StrEnum

from hope.domain.strategy_family import ResearchMarket


class SyntheticSettlement(StrEnum):
    CASH = "CASH"
    DELIVERY_UNSUPPORTED = "DELIVERY_UNSUPPORTED"


@dataclass(frozen=True, slots=True)
class SyntheticFuturesContract:
    market: ResearchMarket
    product: str
    contract: str
    currency: str
    multiplier: Decimal
    listed_at: datetime
    last_trade_at: datetime
    final_mark_at: datetime
    settlement: SyntheticSettlement
    initial_margin_per_contract: Decimal
    maintenance_per_contract: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.market, ResearchMarket) or self.currency != ("INR" if self.market is ResearchMarket.INDIA else "USD"):
            raise ValueError("SYNTHETIC_FUTURES_CURRENCY_SCOPE_INVALID")
        if any(not item or item != item.strip() for item in (self.product, self.contract)):
            raise ValueError("SYNTHETIC_FUTURES_IDENTITY_INVALID")
        if not _utc(self.listed_at) < _utc(self.last_trade_at) <= _utc(self.final_mark_at):
            raise ValueError("SYNTHETIC_FUTURES_CONTRACT_CLOCK_INVALID")
        if not isinstance(self.settlement, SyntheticSettlement):
            raise ValueError("SYNTHETIC_FUTURES_SETTLEMENT_INVALID")
        for value in (self.multiplier, self.initial_margin_per_contract, self.maintenance_per_contract):
            _number(value, positive=True)
        if self.maintenance_per_contract > self.initial_margin_per_contract:
            raise ValueError("SYNTHETIC_FUTURES_MARGIN_INVALID")


@dataclass(frozen=True, slots=True)
class SyntheticFuturesPosition:
    contract: SyntheticFuturesContract
    quantity: int
    basis: Decimal
    cash: Decimal
    accounted_at: datetime
    observed_at: datetime | None = None

    def __post_init__(self) -> None:
        if type(self.quantity) is not int:
            raise ValueError("SYNTHETIC_FUTURES_INTEGER_LOTS_REQUIRED")
        _number(self.basis, positive=True)
        _number(self.cash)
        event = _utc(self.accounted_at)
        contract = self.contract
        last_accounting = contract.last_trade_at if self.quantity else contract.final_mark_at
        if not _utc(contract.listed_at) <= event <= _utc(last_accounting):
            raise ValueError("SYNTHETIC_FUTURES_STATE_OUTSIDE_CONTRACT")
        if self.observed_at is not None and _utc(self.observed_at) < event:
            raise ValueError("SYNTHETIC_FUTURES_STATE_CLOCK_INVALID")
        if self.observed_at is None:
            object.__setattr__(self, "observed_at", event)


@dataclass(frozen=True, slots=True)
class SyntheticFuturesPrice:
    contract: SyntheticFuturesContract
    price: Decimal
    event_at: datetime
    available_at: datetime

    def __post_init__(self) -> None:
        _number(self.price, positive=True)
        if _utc(self.event_at) > _utc(self.available_at):
            raise ValueError("SYNTHETIC_FUTURES_PRICE_VISIBILITY_INVALID")


@dataclass(frozen=True, slots=True)
class SyntheticFuturesSettlement:
    position: SyntheticFuturesPosition
    variation: Decimal
    maintenance_shortfall: Decimal
    cash_deficit: Decimal
    final: bool


@dataclass(frozen=True, slots=True)
class SyntheticFuturesRoll:
    closed: SyntheticFuturesPosition
    reopened: SyntheticFuturesPosition
    realized_variation: Decimal
    transaction_cost: Decimal


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("SYNTHETIC_FUTURES_AWARE_CLOCK_REQUIRED")
    return value.astimezone(UTC)


def _number(value: Decimal, *, positive: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or (positive and value <= 0):
        raise ValueError("SYNTHETIC_FUTURES_NUMERIC_INVALID")


def apply_synthetic_futures_settlement(
    position: SyntheticFuturesPosition, mark: SyntheticFuturesPrice, *, evaluated_at: datetime,
) -> SyntheticFuturesSettlement:
    """Reset basis and book synthetic variation at observation, using no real clearing timetable."""
    contract = position.contract
    event, available, cutoff = _utc(mark.event_at), _utc(mark.available_at), _utc(evaluated_at)
    if mark.contract != contract or position.quantity == 0:
        raise ValueError("SYNTHETIC_FUTURES_MARK_SCOPE_MISMATCH")
    if (event <= _utc(position.accounted_at) or available > cutoff
            or (position.observed_at is not None and cutoff < _utc(position.observed_at))):
        raise ValueError("SYNTHETIC_FUTURES_MARK_REPLAY_OR_UNAVAILABLE")
    final = event == _utc(contract.final_mark_at)
    daily = _utc(contract.listed_at) <= event <= _utc(contract.last_trade_at) and not final
    if not (daily or final):
        raise ValueError("SYNTHETIC_FUTURES_MARK_OUTSIDE_CONTRACT")
    if final and contract.settlement is not SyntheticSettlement.CASH:
        raise ValueError("SYNTHETIC_FUTURES_DELIVERY_UNSUPPORTED")
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        variation = position.quantity * contract.multiplier * (mark.price - position.basis)
        cash = position.cash + variation
        quantity = 0 if final else position.quantity
        updated = SyntheticFuturesPosition(contract, quantity, mark.price, cash, event, cutoff)
        shortfall = max(Decimal(0), abs(quantity) * contract.maintenance_per_contract - cash) if quantity else Decimal(0)
        return SyntheticFuturesSettlement(updated, variation, shortfall, max(Decimal(0), -cash), final)


def roll_synthetic_futures(
    position: SyntheticFuturesPosition, close_quote: SyntheticFuturesPrice,
    open_quote: SyntheticFuturesPrice, *, executed_at: datetime, transaction_cost: Decimal,
) -> SyntheticFuturesRoll:
    """Model the two explicit legs of a completed roll within a product."""
    old, new = position.contract, open_quote.contract
    instant = _utc(executed_at)
    _number(transaction_cost)
    if transaction_cost < 0:
        raise ValueError("SYNTHETIC_FUTURES_ROLL_COST_INVALID")
    if position.observed_at is not None and instant < _utc(position.observed_at):
        raise ValueError("SYNTHETIC_FUTURES_ROLL_LEG_UNAVAILABLE")
    if (position.quantity == 0 or close_quote.contract != old or old.contract == new.contract
            or (old.market, old.product, old.currency, old.multiplier) != (new.market, new.product, new.currency, new.multiplier)
            or _utc(old.last_trade_at) >= _utc(new.last_trade_at)):
        raise ValueError("SYNTHETIC_FUTURES_ROLL_SCOPE_INVALID")
    for leg in (close_quote, open_quote):
        event = _utc(leg.event_at)
        if not (_utc(position.accounted_at) < event <= _utc(leg.available_at) == instant
                and _utc(leg.contract.listed_at) <= event and instant < _utc(leg.contract.last_trade_at)):
            raise ValueError("SYNTHETIC_FUTURES_ROLL_LEG_UNAVAILABLE")
    with localcontext(Context(prec=38, rounding=ROUND_HALF_EVEN)):
        variation = position.quantity * old.multiplier * (close_quote.price - position.basis)
        cash = position.cash + variation - transaction_cost
        if cash < abs(position.quantity) * new.initial_margin_per_contract:
            raise ValueError("SYNTHETIC_FUTURES_ROLL_COLLATERAL_INSUFFICIENT")
        closed = SyntheticFuturesPosition(old, 0, close_quote.price, cash, instant)
        opened = SyntheticFuturesPosition(new, position.quantity, open_quote.price, cash, instant)
        return SyntheticFuturesRoll(closed, opened, variation, transaction_cost)
