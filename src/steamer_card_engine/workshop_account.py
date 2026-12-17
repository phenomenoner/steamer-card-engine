"""One paper account's inventory, cash and unresolved workshop orders."""

from dataclasses import dataclass
from decimal import Decimal

from .card_program import ProgramError
from .workshop_ownership import PaperOwnership


@dataclass
class PaperOrder:
    side: str
    limit: Decimal
    owner: PaperOwnership


class WorkshopAccount:
    def __init__(self, cash: Decimal, positions: dict[str, int]):
        self.cash = cash
        self.positions = dict(positions)
        self.shorts: dict[tuple[str, str], int] = {}
        self.orders: dict[str, PaperOrder] = {}
        self.audit: list[dict] = []

    def _reservation(self, *, side: str, symbol: str | None = None, strategy: str | None = None) -> int:
        return sum(order.owner.snapshot()["remaining_lots"] for order in self.orders.values()
                   if order.side == side and (symbol is None or order.owner.symbol == symbol)
                   and (strategy is None or order.owner.strategy == strategy))

    def _reserved_cash(self) -> Decimal:
        return sum((order.limit * order.owner.snapshot()["remaining_lots"] * 1000
                    for order in self.orders.values() if order.side in ("buy", "short", "cover")), Decimal(0))

    def submit(self, order_id: str, *, symbol: str, strategy: str, side: str, lots: int,
               price: Decimal, at: str) -> PaperOrder:
        owner = PaperOwnership(symbol, strategy, order_id, lots)
        prior = self.orders.get(order_id)
        if prior:
            original = prior.owner
            if (original.symbol, original.strategy, prior.side, original.quantity, prior.limit) == (
                    symbol, strategy, side, lots, price):
                return prior
            raise ProgramError("ORDER_CONFLICT", "orderId", "原單識別已用於其他委託。")
        if side not in ("buy", "sell", "short", "cover") or not price.is_finite() or price <= 0:
            raise ProgramError("INVALID_PAPER_ORDER", "order", "紙上委託方向或限價有誤。")
        if side == "sell" and lots > self.positions.get(symbol, 0) - self._reservation(side=side, symbol=symbol):
            raise ProgramError("PAPER_POSITION_UNAVAILABLE", "order.lots", "可用庫存不足或已被其他原單保留。")
        if side == "cover" and lots > self.shorts.get((symbol, strategy), 0) - self._reservation(
                side=side, symbol=symbol, strategy=strategy):
            raise ProgramError("PAPER_POSITION_UNAVAILABLE", "order.lots", "可回補的本策略部位不足。")
        if side != "sell" and price * lots * 1000 > self.cash - self._reserved_cash():
            raise ProgramError("PAPER_CASH_UNAVAILABLE", "order.lots", "紙上帳戶可用資金不足。")
        order = self.orders[order_id] = PaperOrder(side, price, owner)
        self.audit.extend({"kind": kind, "order_id": order_id, "at": at, "symbol": symbol,
                           "strategy": strategy, "side": side, "quantity_shares": lots * 1000}
                          for kind in ("intent", "paper_order"))
        return order

    def observe(self, observation: dict, *, at: str) -> bool:
        order = self.orders.get(observation.get("order_id"))
        if order is None:
            return False
        owner = order.owner
        before = owner.snapshot()
        fields = {key: value for key, value in observation.items() if key != "kind"}
        match observation["kind"]:
            case "fill":
                belongs = owner.observe_fill(**fields)
                quantity = owner.snapshot()["filled_lots"] - before["filled_lots"]
                if quantity:
                    sign = 1 if order.side in ("buy", "cover") else -1
                    self.cash -= sign * quantity * order.limit * 1000
                    if order.side in ("buy", "sell"):
                        self.positions[owner.symbol] = self.positions.get(owner.symbol, 0) + sign * quantity
                    else:
                        key = (owner.symbol, owner.strategy)
                        self.shorts[key] = self.shorts.get(key, 0) - sign * quantity
                kind = "paper_fill"
            case "cancel":
                belongs = owner.observe_cancel(**fields)
                quantity = owner.snapshot()["cancelled_lots"] - before["cancelled_lots"]
                kind = "paper_cancel"
            case _:
                return False
        if quantity:
            self.audit.append({"kind": kind, "order_id": owner.order_id, "at": at, "symbol": owner.symbol,
                               "strategy": owner.strategy, "side": order.side, "quantity_shares": quantity * 1000})
        return belongs

    @staticmethod
    def _order_view(order: PaperOrder) -> dict:
        status = order.owner.snapshot()
        if status["inflight"]:
            state = "partially_filled" if status["filled_lots"] else "working"
        else:
            state = "canceled" if status["cancelled_lots"] else "filled"
        return {**status, "side": order.side, "limit_price": str(order.limit), "state": state,
                "remaining_shares": status["remaining_lots"] * 1000}

    def snapshot(self) -> dict:
        return {
            "cash": str(self.cash), "reserved_cash": str(self._reserved_cash()),
            "positions": {symbol: lots * 1000 for symbol, lots in self.positions.items() if lots},
            "shortPositions": [{"symbol": symbol, "strategy": strategy, "shares": lots * 1000}
                               for (symbol, strategy), lots in self.shorts.items() if lots],
            "orders": [self._order_view(order) for order in self.orders.values()],
            "audit": list(self.audit),
        }


def ioc_observations(order: PaperOrder, available_lots: int) -> list[dict]:
    owner = order.owner
    scope = {"symbol": owner.symbol, "strategy": owner.strategy, "order_id": owner.order_id}
    filled = min(owner.quantity, available_lots)
    observations = [{"kind": "fill", **scope, "fill_id": owner.order_id + "-fill", "lots": filled}] if filled else []
    if filled < owner.quantity:
        observations.append({"kind": "cancel", **scope, "event_id": owner.order_id + "-cancel",
                             "lots": owner.quantity - filled})
    return observations
