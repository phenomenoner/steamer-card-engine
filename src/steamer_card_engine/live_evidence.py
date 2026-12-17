"""Require a unique broker identity and independent query readback for each mutation."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from threading import Lock

from .acceptance_matching import Callback, ReportIndex, _code, _key, _number, identifier
from .acceptance_session import records, scoped_rows
from .live_journal import order_key
from .live_plan import Blocked, TZ, digest, step

TASKS = {"I": "NewOrder", "M": "UpdatePrice", "D": "CancelOrder"}


@dataclass
class Ticket:
    side: str
    trade: object
    price: Decimal
    number: str = ""
    changed: Decimal | None = None
    cancelling: bool = False
    acks: dict = field(default_factory=dict)
    fill: Decimal | None = None
    fill_id: str = ""
    reported_at: datetime | None = None
    proofs: dict = field(default_factory=dict)
    callbacks: dict = field(default_factory=dict)

    @property
    def active(self):
        return "I" in self.acks and not self.fill and "D" not in self.acks

    @property
    def required(self):
        return {"I", *({"M"} if self.changed else set()), *({"D"} if self.cancelling else set())}

    def require_terminal(self):
        # get_trades() omits failures as well as fills and cancellations. A
        # missing active row by itself cannot authorize a sale or a release.
        status = self.trade.order_status
        expected = "Filled" if self.fill else "Cancelled"
        if (
            not self.number
            or set(self.acks) != self.required
            or bool(self.fill) == ("D" in self.acks)
            or _code(status.status) != expected
            or _number(status.modified_quantity, whole=True) != 0
        ):
            raise Blocked("券商委託終態或餘量與查回結果不符，請人工核對。")

    def bind(self):
        """Never infer an order number from a similar order, a name, time or price."""
        value = identifier(getattr(self.trade.order, "order_id", None))
        if (self.number and self.number != value) or any(
            _code(op.status) == "Failed" for op in self.trade.operations
        ):
            raise Blocked("SDK 回報拒絕或識別異動，請至券商端查核。")
        if value:
            self.number = value
        return value

    def confirmed(self, fn, seq):
        ops = [x for x in self.trade.operations if _code(x.task) == TASKS[fn]]
        if len(ops) != 1:
            raise Blocked("SDK 操作識別不唯一，請核對券商回報。")
        op = ops[0]
        if _code(op.status) == "Pending":
            return False
        if _code(op.status) != "Success" or identifier(op.nid) != seq:
            raise Blocked("委託操作序號或狀態與查詢不符。")
        return True


class Callbacks:
    def __init__(self, clock):
        self.clock = clock
        self.lock = Lock()
        self.items = []
        self.invalid = False

    def receive(self, event):
        at = self.clock.mono()
        with self.lock:
            try:
                message = Callback.copy(event)
                if message.status == "Pending":
                    return
                if len(self.items) >= 2048:
                    self.invalid = True
                else:
                    self.items.append((at, message))
            except Exception:
                self.invalid = True

    def match(self, ticket, index):
        with self.lock:
            if self.invalid:
                raise Blocked("交易回呼不完整或超出容量，停止新增交易。")
            items = tuple(self.items)
        for at, message in items:
            if message.order != ticket.number:
                continue
            kind = index.classify(message)
            if kind == "pending":
                continue
            if kind != "matched":
                raise Blocked("回呼與本輪委託的帳戶或內容不符。")
            if message.task == "F":
                if message.price != ticket.fill or message.quantity != 1:
                    raise Blocked("成交回呼與查回數量或價格不符。")
            elif message.task not in ticket.acks:
                continue
            elif ticket.acks[message.task] != message.sequence:
                raise Blocked("委託回呼與操作序號不符。")
            ticket.callbacks.setdefault(message.task, at)


def _fingerprint(rows):
    """Reseal only stable, relevant fields. Never export account or order identifiers."""
    fields = (
        "Account",
        "BrokerId",
        "SubAccount",
        "OmniAccount",
        "StockID",
        "OrderNo",
        "Market",
        "TradeDate",
        "Side",
        "OrdLot",
        "OrdClass",
        "OrderFunc",
        "CNT",
        "CNTN",
        "ReportTime",
        "ReportTimeN",
        "Price",
        "Qty",
        "BeforeQty",
        "BeforeQtyN",
        "AfterQty",
        "AfterQtyN",
        "ErrCode",
        "MarketNo",
        "MarketNoN",
        "DealQty",
        "DealQtyN",
        "PriceN",
        "SumQtyN",
        "TimeInForceN",
        "PriceFlagN",
    )

    def stable(row):
        return tuple((type(row.get(k)).__name__, str(row.get(k)).strip()) for k in fields)

    return digest(["operation-v2", sorted({stable(r) for r in rows})])


def report_time(day, row):
    stamp = identifier(row.get("ReportTimeN"))
    try:
        if len(stamp) != 12 or not stamp.isascii() or not stamp.isdecimal():
            raise ValueError
        result = datetime.strptime(day + stamp, "%Y%m%d%H%M%S%f").replace(tzinfo=TZ)
        if row.get("ReportTime") and str(row["ReportTime"]).strip() != stamp[:6]:
            raise ValueError
        return result
    except ValueError:
        raise Blocked("無法核對券商成交回報時間，請立即人工接手。") from None


class Book:
    def __init__(self, account, broker, accounts, plan, account_hash, retired):
        self.account = account
        self.broker = broker
        self.accounts = accounts
        self.plan = plan
        self.account_hash = account_hash
        self.retired = retired
        self.day = plan.day.strftime("%Y%m%d")
        self.previous = None
        self.latest = {}

    def _scope(self, table, method, numbers):
        rows = records(table)
        selected, counts = scoped_rows(rows, method, self.account, self.accounts)
        if counts["unidentified"] or counts["conflict"]:
            raise Blocked("報表包含無法確認帳戶或分公司的項目。")
        if any(
            identifier(r.get("OrderNo")) in numbers and identifier(r.get("Account")) != self.account
            for r in rows
        ):
            raise Blocked("不同帳戶出現相同委託編號，無法唯一歸屬。")
        if any(not identifier(r.get("StockID")) for r in selected):
            raise Blocked("本戶報表缺少商品代號。")
        if any(
            identifier(r.get("OrderNo")) in numbers
            and identifier(r.get("StockID")) != self.plan.symbol
            for r in selected
        ):
            raise Blocked("同一委託編號出現不同商品。")
        return [r for r in selected if identifier(r["StockID"]) == self.plan.symbol]

    def read(self, api, tickets, callbacks):
        known = {t.number for t in tickets if t.bind()}
        if len(known) != sum(bool(t.number) for t in tickets):
            raise Blocked("進出場委託識別重複。")
        orders = self._scope(api.Account.OrderReport(), "OrderReport", known)
        fills = self._scope(api.Account.ExecReport(), "ExecReport", known)
        if len(known) != len(tickets):
            # A synchronous return, a Pending notification or an unrelated table row
            # is never an acknowledgement. No dependent action is possible here.
            return False
        groups = {}
        for row in orders + fills:
            number = identifier(row.get("OrderNo"))
            if not number:
                raise Blocked("同檔回報缺少委託識別。")
            groups.setdefault(number, []).append(row)
        current = {}
        history = set()
        for number, rows in groups.items():
            key = order_key(self.account_hash, number)
            if number not in known:
                if self.retired.get(key) != _fingerprint(rows):
                    raise Blocked("本戶已有同檔委託或成交，請改選未使用的標的。")
                history.add(key)
            elif key in self.retired:
                raise Blocked("委託編號與先前批次重複。")
            else:
                current[key] = _fingerprint(rows)
        if set(self.retired) != history:
            raise Blocked("本戶已核銷的同檔歷史回報有缺漏，請人工核對。")
        orders = [r for r in orders if identifier(r["OrderNo"]) in known]
        fills = [r for r in fills if identifier(r["OrderNo"]) in known]
        index = ReportIndex(self.account, self.broker, self.day)
        counts = index.ingest(orders, fills, self.previous)
        if any(
            counts[k] for k in ("order_invalid", "rejected", "fill_invalid", "lost", "lost_orders")
        ) or (index.conflicts or index.uncertain):
            raise Blocked("本輪報表有缺漏、拒單或數量衝突，請核對券商端。")
        self.previous = index
        for ticket in tickets:
            self._update(ticket, groups.get(ticket.number, []), index)
            callbacks.match(ticket, index)
        self.latest = current
        return all(t.required == set(t.acks) for t in tickets)

    def _update(self, ticket, rows, index):
        acks, fill, fill_id = {}, None, ""
        proofs, reported_at = {}, None
        for row in rows:
            key = _key(row, self.day)
            seq, fn = identifier(row["CNT"]), _code(row["OrderFunc"])
            receipt = _fingerprint([row])
            if fn in proofs and proofs[fn] != receipt:
                raise Blocked("同一操作的識別或內容衝突。")
            proofs[fn] = receipt
            if (
                not key
                or key[:2] != (self.account, self.broker)
                or key[3:5] != ("0", "0")
                or key[7:] != (ticket.side, "0", "", "")
                or _code(row.get("TimeInForceN")) != "R"
                or _code(row.get("PriceFlagN")) != "2"
            ):
                raise Blocked("回報與本戶上市現股整張限價 ROD 契約不符。")
            if fn == "F":
                if key in index.incomplete:
                    raise Blocked("成交無法唯一關聯至本輪委託。")
                seq_id = identifier(row.get("MarketNoN"))
                qty, price, _, _ = index.fills[(key, seq_id)]
                if (
                    qty != 1
                    or (fill_id and seq_id != fill_id)
                    or _number(row.get("DealQty")) != qty
                    or _number(row.get("Price")) != price
                    or (ticket.side == "B" and price > ticket.price)
                    or (ticket.side == "S" and price < ticket.price)
                ):
                    raise Blocked("成交數量或價格超出本輪委託，請人工接手。")
                fill_id, fill = seq_id, step(price, 0, self.plan.day)
                reported_at = report_time(self.day, row)
                continue
            if fn not in ticket.required or (fn in acks and acks[fn] != seq):
                raise Blocked("出現未授權或重複的操作。")
            if (
                _number(row.get("AfterQty")) != (0 if fn == "D" else 1)
                or (
                    fn != "D"
                    and _number(row["Price"]) != (ticket.price if fn == "I" else ticket.changed)
                )
                or (fn == "I" and _number(row.get("Qty")) != 1)
            ):
                raise Blocked("委託限價或餘量不符，停止後續操作。")
            if ticket.confirmed(fn, seq):
                acks[fn] = seq
        if not ticket.acks.items() <= acks.items() or (
            ticket.fill and (ticket.fill, ticket.fill_id) != (fill, fill_id)
        ):
            raise Blocked("先前查到的操作或成交已缺漏。")
        if fill and "D" in acks:
            raise Blocked("同一張同時出現全成及撤銷，請人工查核。")
        if fill and "M" in acks and ticket.side == "B" and fill > ticket.changed:
            raise Blocked("買進成交高於已確認的降價，請人工查核改價及成交順序。")
        if not ticket.proofs.items() <= proofs.items():
            raise Blocked("先前已確認的回報識別或內容有異動。")
        ticket.proofs, ticket.reported_at = proofs, reported_at
        ticket.acks, ticket.fill, ticket.fill_id = acks, fill, fill_id
