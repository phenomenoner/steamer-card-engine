"""Explicit offline position origins and ownership of one paper order."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation


def _identity(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _lots(value: object, name: str, *, zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < (0 if zero else 1):
        raise ValueError(f"{name} must be a {'nonnegative' if zero else 'positive'} integer")
    return value


def select_positions(rows: list[dict], *, intraday_only: bool) -> list[dict]:
    """Select normalized seeds by typed origin; fill IDs are unique within the input."""
    if not isinstance(intraday_only, bool):
        raise ValueError("intraday_only must be a bool")
    selected, fills = [], {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("position must be a mapping")
        _identity(row.get("symbol"), "symbol")
        _lots(row.get("lots"), "lots")
        _identity(row.get("round"), "round")
        try:
            basis = Decimal(str(row["basis"]))
            if not basis.is_finite() or basis <= 0:
                raise ValueError("basis must be positive and finite")
        except (KeyError, InvalidOperation) as exc:
            raise ValueError("basis must be positive and finite") from exc
        origin = row.get("origin")
        if origin not in ("opening", "confirmed_fill"):
            raise ValueError("unknown position origin")
        if origin == "confirmed_fill":
            fill_id = _identity(row.get("fill_id"), "fill_id")
            if fill_id in fills:
                if fills[fill_id] != row:
                    raise ValueError("conflicting fill_id")
                continue
            fills[fill_id] = dict(row)
        if not intraday_only or origin == "confirmed_fill":
            selected.append(dict(row))
    return selected


class PaperOwnership:
    """Accumulate confirmed fills and a terminal cancellation for one paper order.

    Unknown remainder stays reserved, including after a terminal cancel observation.
    Events for a different symbol, strategy, or order are ignored.
    """

    def __init__(self, symbol: str, strategy: str, order_id: str, quantity: int) -> None:
        self.symbol = _identity(symbol, "symbol")
        self.strategy = _identity(strategy, "strategy")
        self.order_id = _identity(order_id, "order_id")
        self.quantity = _lots(quantity, "quantity")
        self._fills: dict[str, int] = {}
        self._cancel: tuple[str, int] | None = None

    def _matches(self, symbol: str, strategy: str, order_id: str) -> bool:
        return (symbol, strategy, order_id) == (self.symbol, self.strategy, self.order_id)

    def observe_fill(self, *, symbol: str, strategy: str, order_id: str,
                     fill_id: str, lots: int) -> bool:
        if not self._matches(symbol, strategy, order_id):
            return False
        _identity(fill_id, "fill_id")
        _lots(lots, "lots")
        if fill_id in self._fills:
            if self._fills[fill_id] != lots:
                raise ValueError("conflicting fill_id")
            return True
        if lots > self.snapshot()["remaining_lots"]:
            raise ValueError("fill exceeds unresolved order quantity")
        self._fills[fill_id] = lots
        return True

    def observe_cancel(self, *, symbol: str, strategy: str, order_id: str,
                       event_id: str, lots: int) -> bool:
        if not self._matches(symbol, strategy, order_id):
            return False
        _identity(event_id, "event_id")
        _lots(lots, "lots", zero=True)
        event = (event_id, lots)
        if self._cancel is not None:
            if self._cancel != event:
                raise ValueError("conflicting terminal cancellation")
            return True
        if lots > self.snapshot()["remaining_lots"]:
            raise ValueError("cancellation exceeds unresolved order quantity")
        self._cancel = event
        return True

    def snapshot(self) -> dict:
        filled = sum(self._fills.values())
        cancelled = self._cancel[1] if self._cancel else 0
        remaining = self.quantity - filled - cancelled
        return {"symbol": self.symbol, "strategy": self.strategy, "order_id": self.order_id,
                "quantity": self.quantity, "filled_lots": filled, "cancelled_lots": cancelled,
                "remaining_lots": remaining, "inflight": remaining > 0}
