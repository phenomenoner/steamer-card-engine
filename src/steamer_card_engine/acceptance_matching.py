"""Read-only evidence for a single TW securities login.

The SDK's order callbacks can be accountless. Keep private report keys only for
this observation. Never emit an account, symbol, order/fill ID, price or quantity
from this module. A matched callback is an observation, not an execution.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import NamedTuple


def identifier(value):
    """A pandas number cannot recover the leading zeros in a broker identifier."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.lower() in {"", "nan", "none", "<na>", "nat", "null"}:
        return ""
    if not value.isprintable() or len(value) > 128 or any(c in value for c in "*•…"):
        return ""
    return value


def _code(value):
    value = getattr(value, "value", value)
    return str(value) if type(value) is int else identifier(value)


def _number(value, *, whole=False):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or not 0 <= amount <= 10**12:
        return None
    if whole and amount != amount.to_integral_value():
        return None
    return amount


class Key(NamedTuple):
    account: str
    broker: str
    day: str
    market: str
    lot: str
    order: str
    symbol: str
    side: str
    category: str
    subaccount: str
    omnibus: str


def _key(row, day):
    # A genuinely empty optional sub-account is common. Do not collapse a masked
    # or numerically coerced identity into that same scope.
    for field in ("SubAccount", "OmniAccount"):
        raw = row.get(field)
        if (
            raw is not None
            and str(raw).strip().lower() not in {"", "nan", "<na>"}
            and not identifier(raw)
        ):
            return None
    key = Key(
        identifier(row.get("Account")),
        identifier(row.get("BrokerId")),
        identifier(row.get("TradeDate")),
        _code(row.get("Market")),
        _code(row.get("OrdLot")),
        identifier(row.get("OrderNo")),
        identifier(row.get("StockID")),
        _code(row.get("Side")),
        _code(row.get("OrdClass")),
        identifier(row.get("SubAccount")),
        identifier(row.get("OmniAccount")),
    )
    if (
        not all(key[:9])
        or key.day != day
        or key.side not in {"B", "S"}
        or key.lot not in {"0", "1", "2", "4"}
        or key.category not in {"0", "3", "4", "6", "7", "8", "9"}
    ):
        return None
    return key


_TASKS = {"NewOrder": "I", "UpdatePrice": "M", "UpdateQty": "C", "CancelOrder": "D", "Deal": "F"}


@dataclass(frozen=True)
class Callback:
    task: str
    status: str
    order: str
    sequence: str
    symbol: str
    side: str
    lot: str
    category: str
    account: str
    broker: str
    quantity: Decimal | None
    price: Decimal | None

    @classmethod
    def copy(cls, event):
        def attr(name):
            return getattr(event, name, None)

        for field in ("account", "broker_id"):
            if attr(field) is not None and not identifier(attr(field)):
                raise ValueError("incomplete event identity")
        return cls(
            _TASKS.get(_code(attr("task")), ""),
            _code(attr("status")),
            identifier(attr("order_id")),
            identifier(attr("seqno")),
            identifier(attr("symbol")),
            _code(attr("action")),
            _code(attr("odd_lot")),
            _code(attr("order_cond")),
            identifier(attr("account")),
            identifier(attr("broker_id")),
            _number(attr("quantity"), whole=True),
            _number(attr("price")),
        )


class EventBuffer:
    """One callback buffer per login. SDK threads must never query the broker."""

    def __init__(self, limit=2048):
        self.lock = Lock()
        self.limit = limit
        self.events = []
        self.dropped = 0
        self.closed = False

    def receive(self, event):
        with self.lock:
            if self.closed:
                return
            if len(self.events) >= self.limit:
                self.dropped += 1
                return
            try:
                self.events.append(Callback.copy(event))
            except Exception:
                # A malformed third-party event must not take down the SDK callback thread.
                self.dropped += 1

    def finish(self, index):
        with self.lock:
            self.closed = True
            events, dropped = self.events, self.dropped
            self.events = []
        totals = Counter()
        timeline = []
        seen = set()
        for i, event in enumerate(events, 1):
            result = index.classify(event)
            totals[result] += 1
            # Equal Deal callbacks may be two different real fills. Do not count or
            # deduplicate fills here. Their identity comes from ExecReport only.
            repeated = event in seen
            if repeated:
                totals["similar"] += 1
            seen.add(event)
            if i <= 32:
                timeline.append(
                    dict(
                        index=i, operation=event.task or "unknown", result=result, similar=repeated
                    )
                )
        return dict(
            received=len(events) + dropped,
            matched=totals["matched"],
            ambiguous=totals["ambiguous"],
            other=totals["other"],
            pending=totals["pending"],
            conflict=totals["conflict"],
            similar=totals["similar"],
            dropped=dropped,
            timeline=timeline,
            truncated=max(0, len(events) - len(timeline)),
        )


class ReportIndex:
    """Index *all* accounts before deciding uniqueness in the selected one."""

    def __init__(self, account, broker, day):
        self.account = account
        self.broker = broker
        self.day = day
        self.candidates = defaultdict(set)
        self.scopes = defaultdict(set)
        self.fill_values = set()
        self.uncertain = set()
        self.accepted = {}
        self.fills = {}
        self.conflicts = set()
        self.incomplete = set()
        self.complete_tables = False

    def ingest(self, order_rows, fill_rows, previous=None):
        self.complete_tables = order_rows is not None and fill_rows is not None
        counts = Counter()
        for method, rows in (("order", order_rows), ("fill", fill_rows)):
            for row in rows or ():
                key = _key(row, self.day)
                number = identifier(row.get("OrderNo"))
                fn = _code(row.get("OrderFunc"))
                cnt = identifier(row.get("CNT"))
                selected = (identifier(row.get("Account")), identifier(row.get("BrokerId"))) == (
                    self.account,
                    self.broker,
                )
                if number and (not key or not cnt or not fn):
                    self.uncertain.add(number)
                if not key:
                    if selected:
                        counts[method + "_invalid"] += 1
                    continue
                if cnt and fn:
                    self.scopes[number, fn, cnt].add(key)
                if method == "order":
                    success = _code(row.get("ErrCode")) == "0"
                    qty = _number(row.get("AfterQty", row.get("AfterQtyN")), whole=True)
                    price = _number(row.get("Price"))
                    if cnt and fn in ("I", "M", "C", "D"):
                        self.candidates[(number, fn, cnt)].add((key, success, qty, price))
                    if not selected:
                        continue
                    if not success:
                        counts["rejected" if _code(row.get("ErrCode")) else "order_invalid"] += 1
                        continue
                    if fn != "I":
                        if fn not in ("M", "C", "D"):
                            counts["order_invalid"] += 1
                        continue
                    if not qty or price is None:
                        counts["order_invalid"] += 1
                        self.incomplete.add(key)
                        continue
                    identity = (qty, cnt, price)
                    if key in self.accepted and self.accepted[key] != identity:
                        self.conflicts.add(key)
                    self.accepted[key] = identity
                else:
                    seq = identifier(row.get("MarketNoN"))
                    qty = _number(row.get("DealQtyN"), whole=True)
                    price = _number(row.get("PriceN"))
                    if cnt and fn == "F":
                        self.candidates[(number, fn, cnt)].add((key, True, qty, price))
                    if not selected:
                        continue
                    cumulative = _number(row.get("SumQtyN", 0), whole=True)
                    if not seq or not qty or not price or fn != "F" or cumulative is None:
                        counts["fill_invalid"] += 1
                        self.incomplete.add(key)
                        continue
                    identity = (key, seq)
                    value = (qty, price, cumulative, identifier(row.get("ReportTimeN")))
                    if identity in self.fills:
                        if self.fills[identity] != value:
                            self.conflicts.add(key)
                        else:
                            counts["duplicates"] += 1
                    else:
                        self.fills[identity] = value
                        self.fill_values.add((key, qty, price))
        if previous is not None:
            # A closing query must not erase a collision seen earlier in this login.
            self.uncertain.update(previous.uncertain)
            # Retain earlier ambiguity, never reuse an obsolete acknowledgement.
            for name, scopes in previous.scopes.items():
                self.scopes[name].update(scopes)
            for identity, value in previous.fills.items():
                if identity not in self.fills:
                    counts["lost"] += 1
                elif self.fills[identity] != value:
                    self.conflicts.add(identity[0])
                else:
                    counts["replayed"] += 1
            for key, value in previous.accepted.items():
                if key not in self.accepted:
                    counts["lost_orders"] += 1
                elif self.accepted[key] != value:
                    self.conflicts.add(key)
            self.conflicts.update(previous.conflicts)
        by_number = defaultdict(set)
        for key in self.accepted:
            by_number[key[:6]].add(key)
        for group in by_number.values():
            if len(group) != 1:
                self.conflicts.update(group)
        by_order = defaultdict(list)
        for (key, _), value in self.fills.items():
            by_order[key].append(value)
        for key, items in by_order.items():
            if key not in self.accepted:
                self.incomplete.add(key)
                continue
            volume = sum(q for q, *_ in items)
            if volume > self.accepted[key][0]:
                self.conflicts.add(key)
            # Some SDK reports use zero for unavailable cumulative quantities.
            # Positive cumulative ranges cannot overlap or exceed the known total.
            end = 0
            for total, qty in sorted((total, q) for q, _, total, _ in items if total):
                if total > volume or total - qty < end:
                    self.conflicts.add(key)
                end = total
        valid = set(self.accepted) - self.conflicts
        matched = sum(key in valid and key not in self.incomplete for key, _ in self.fills)
        return dict(
            order_keys=len(valid),
            unique_fills=len(self.fills),
            matched=matched,
            rejected=counts["rejected"],
            order_invalid=counts["order_invalid"],
            fill_invalid=counts["fill_invalid"],
            duplicates=counts["duplicates"],
            replayed=counts["replayed"],
            lost=counts["lost"],
            lost_orders=counts["lost_orders"],
            conflicts=len(self.conflicts),
        )

    def classify(self, event):
        if not self.complete_tables or not (event.task and event.order and event.sequence):
            return "pending"
        if bool(event.account) != bool(event.broker):
            return "pending"
        if event.account and (event.account, event.broker) != (self.account, self.broker):
            return "other"
        identity = event.order, event.task, event.sequence
        candidates = self.candidates.get(identity, set())
        scopes = self.scopes.get(identity, set())
        if event.account:
            candidates = {row for row in candidates if row[0][:2] == (self.account, self.broker)}
            scopes = {key for key in scopes if key[:2] == (self.account, self.broker)}
        if not candidates:
            return "pending"
        if len(scopes) != 1 or event.order in self.uncertain:
            return "ambiguous"
        key = next(iter(candidates))[0]
        if key[:2] != (self.account, self.broker):
            return "other"
        if key in self.conflicts:
            return "conflict"
        if key not in self.accepted or key in self.incomplete:
            return "pending"
        if not all((event.symbol, event.side, event.lot, event.category)):
            return "pending"
        if (event.symbol, event.side, event.lot, event.category) != (
            key.symbol,
            key.side,
            key.lot,
            key.category,
        ):
            return "conflict"
        if event.task == "F":
            if (
                event.status not in ("", "Success", "Filled", "PartFilled")
                or not event.quantity
                or not event.price
            ):
                return "pending"
            if (key, event.quantity, event.price) not in self.fill_values:
                return "pending"
        elif event.status != "Success":
            return "pending"
        return (
            "matched"
            if any(
                ok
                and qty is not None
                and qty == event.quantity
                and price is not None
                and price == event.price
                for _, ok, qty, price in candidates
            )
            else "conflict"
        )
