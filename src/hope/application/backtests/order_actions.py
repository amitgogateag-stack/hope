"""Explicit exposure semantics for simulated research orders."""

from enum import StrEnum

from hope.domain.execution.models import Environment, OrderSide
from hope.domain.signal.models import SignalType
from hope.domain.trading.kernel import OrderIntent


class ResearchOrderAction(StrEnum):
    BUY_TO_OPEN = "BUY_TO_OPEN"
    SELL_TO_CLOSE = "SELL_TO_CLOSE"
    SELL_SHORT = "SELL_SHORT"
    BUY_TO_COVER = "BUY_TO_COVER"

    @property
    def risk_effect(self) -> str:
        if self in (self.BUY_TO_OPEN, self.SELL_SHORT):
            return "OPEN_RISK"
        return "REDUCE_RISK"


_ACTIONS = {
    (SignalType.ENTRY, OrderSide.BUY): ResearchOrderAction.BUY_TO_OPEN,
    (SignalType.ENTRY, OrderSide.SELL): ResearchOrderAction.SELL_SHORT,
    (SignalType.EXIT, OrderSide.SELL): ResearchOrderAction.SELL_TO_CLOSE,
    (SignalType.EXIT, OrderSide.BUY): ResearchOrderAction.BUY_TO_COVER,
}


def research_order_action(intent: OrderIntent | None) -> ResearchOrderAction | None:
    if intent is None:
        return None
    if intent.environment not in {Environment.RESEARCH, Environment.BACKTEST, Environment.WALK_FORWARD}:
        raise ValueError("RESEARCH_ORDER_REQUIRES_SIMULATION_ENVIRONMENT")
    try:
        return _ACTIONS[intent.signal_type, intent.side]
    except KeyError as error:
        raise ValueError("RESEARCH_ORDER_ACTION_UNKNOWN") from error
