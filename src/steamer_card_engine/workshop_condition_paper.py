"""Bridge workshop condition cards to the existing offline paper matcher."""

from __future__ import annotations

from datetime import date, time
from decimal import Decimal

from .card_program import SESSION, price
from .offline_replay import OfflineReplay
from .workshop_plan import number


class ConditionPaper:
    """An isolated simulated account for one touch or volume card and its pool."""

    def __init__(self, plan_id: str, trade_date: str, pool: list[str], card: str,
                 params: dict, *, cash: str = "10000000") -> None:
        if card not in ("touch", "volume"):
            raise ValueError("condition paper supports touch and volume cards")
        date.fromisoformat(trade_date)
        if not isinstance(pool, list) or any(not isinstance(s, str) or not s for s in pool):
            raise ValueError("pool must contain nonempty symbols")
        self.plan_id, self.trade_date, self.card = plan_id, trade_date, card
        self.symbols = list(dict.fromkeys(pool))
        self.alias = {symbol: f"symbol-{index}" for index, symbol in enumerate(self.symbols)}
        self.reverse = {value: key for key, value in self.alias.items()}
        self.threshold = Decimal(price(str(params["price"]), "params.price"))
        self.lots = self._whole(params["lots"], "lots", minimum=1)
        self.quantity = self._whole(params.get("quantity", 1), "quantity", minimum=1)
        cash_value = number(cash)
        if cash_value < 0:
            raise ValueError("cash must not be negative")
        cash_string = format(cash_value, "f")
        if cash_value:
            price(cash_string, "cash")
        target = {"timezone_offset_minutes": 480, "open": "09:00", "close": "13:30",
                  "session": SESSION, "lot_size": 1000, "max_quote_age_ms": 0,
                  "contracts": {alias: {"tick": "0.01"} for alias in self.reverse}}
        self.replay = OfflineReplay({"plan": {"cards": []}}, target,
                                    {"positions": {}, "cash": cash_string,
                                     "trade_date": trade_date})
        self.sequence = 0
        self._last_time: time | None = None

    @staticmethod
    def _whole(value: object, label: str, *, minimum: int) -> int:
        parsed = number(value)
        if parsed != parsed.to_integral_value() or not minimum <= parsed <= 1_000_000:
            raise ValueError(f"{label} must be a whole number between {minimum} and 1000000")
        return int(parsed)

    def feed(self, at: str, quotes: dict[str, dict]) -> None:
        clock = time.fromisoformat(at)
        if clock.tzinfo is not None or self._last_time is not None and clock < self._last_time:
            raise ValueError("frames must use nondecreasing local market time")
        if not isinstance(quotes, dict):
            raise ValueError("quotes must be a symbol mapping")
        normalized = []
        for symbol, quote in quotes.items():
            if symbol not in self.alias:
                continue
            value = price(str(quote["price"]), "quote.price")
            volume = self._whole(quote["lots"], "quote.lots", minimum=0)
            normalized.append((self.alias[symbol], value, volume))
        self._last_time = clock
        timestamp = f"{self.trade_date}T{clock.isoformat()}+08:00"
        for symbol, value, volume in normalized:
            # Insert only eligible cards; matching of preexisting orders still happens first.
            card_id = f"card-{symbol}"
            eligible = (volume > 0 and (self.card != "volume" or volume >= self.quantity))
            self.replay.cards = [{
                "id": card_id,
                "rules": [{"id": "condition", "input": {"symbol": symbol, "max_age_ms": 0},
                           "threshold": str(self.threshold), "operator": "gte",
                           "intent": {"symbol": symbol, "side": "buy", "lots": self.lots,
                                      "limit_price": value}}],
            }] if eligible else []
            self.sequence += 1
            self.replay.feed({"id": f"quote-{self.sequence}", "kind": "quote", "at": timestamp,
                              "symbol": symbol, "price": value, "match_kind": "regular_trade",
                              "quantity_units": volume})

    def snapshot(self) -> dict:
        orders = [{"order_id": order.order_id, "symbol": self.reverse[order.symbol],
                   "side": order.side, "limit_price": format(order.limit, "f"),
                   "remaining_shares": order.remaining, "state": order.state}
                  for order in self.replay.orders.values()]
        audit = [{**event, **({"symbol": self.reverse[event["symbol"]]}
                              if event.get("symbol") in self.reverse else {})}
                 for event in self.replay.trace]
        denied = any(event["kind"] == "risk_denied" for event in audit)
        if any(order["state"] in ("working", "partially_filled") for order in orders):
            outcome = "working"
        elif denied:
            outcome = "insufficient"
        elif orders and all(order["state"] == "filled" for order in orders):
            outcome = "filled"
        else:
            outcome = "awaiting-trigger"
        _, reserved = self.replay._reserved("buy", "")
        return {"plan_id": self.plan_id, "outcome": outcome,
                "cash": format(self.replay.cash, "f"), "reserved_cash": format(reserved, "f"),
                "positions": {self.reverse[symbol]: shares
                              for symbol, shares in self.replay.positions.items()},
                "orders": orders, "audit": audit}
