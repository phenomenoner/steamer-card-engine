"""In-memory rehearsal. No SDK import, account selection, real clock or durable proof."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, time, timedelta
from decimal import Decimal
import sqlite3
from types import SimpleNamespace as Row

from .live_broker import Broker
from .live_engine import Attempt
from .live_journal import Journal
from .live_plan import Blocked, LOT, TZ, step
from .live_signals import Feed

_ENUMS = Row(
    Action=Row(Buy="B", Sell="S"),
    OrderCond=Row(CASH=0),
    TimeInForce=Row(ROD=0),
    OddLot=Row(Common=0),
)


class Scenario:
    """A deterministic one-symbol SDK double, also used for fault-injection tests."""

    def __init__(self, plan, branch):
        self.plan, self.branch, self.elapsed = plan, branch, 0.0
        self._account, self._broker_id = "demo", "local"
        self._show = True
        self.simulation = plan.station == "test"
        self._logged_account = ("fixture", self.simulation)
        self.Account = self.Order = self
        self.orders, self.fills, self.trades, self.calls = [], [], {}, []
        self.position = 0
        self.feed = None
        self.count = 0

    def login_info(self):
        return {"證券": {"account": self._account, "broker_id": self._broker_id}}

    def set_disconnect_cb(self, cb):
        self.disconnect = cb

    def set_event(self, cb):
        self.emit = cb

    def TSECreditInfo(self, symbol):
        self._Credit = [
            dict(
                StockNo=symbol,
                Market="H",
                Currency="TWD",
                StockType="10",
                DTCode="Y",
                ErrCode="0",
                TradeUnit="1000",
                BrokerWarn="0",
                MarketControl="0",
                DealStatus="0",
            )
        ]
        return self._Credit[:1]

    def OrderReport(self):
        return list(self.orders)

    def ExecReport(self):
        return list(self.fills)

    def InventorySum(self, unit):
        amounts = {
            side + "_" + field + kind: 0
            for kind in "03495"
            for side in ("I", "O")
            for field in ("ORDQTY", "MATQTY")
        }
        amounts.update(I_ORDQTY0=self.position, I_MATQTY0=self.position)
        details = (
            [
                dict(
                    Account=self._account,
                    BrokerID=self._broker_id,
                    Symbol=self.plan.symbol,
                    MKTYPE="1",
                    QUNIT="1000",
                    DTCHECK0="Y",
                    **amounts,
                    NETQTY0=self.position,
                    NETQTY3=0,
                    NETQTY4=0,
                    NETQTY5=0,
                    NETQTY9=0,
                    SALEQTY0=self.position,
                )
            ]
            if self.position
            else []
        )
        self._p = [dict(Code="MS0000", Detail=details)]
        return details

    def get_trades(self):
        return {k: t for k, t in self.trades.items() if t.order_status.status == "Submitted"}

    def _event(self, trade, fn, price):
        task = {"I": "NewOrder", "M": "UpdatePrice", "D": "CancelOrder", "F": "Deal"}[fn]
        order = trade.order
        qty = int(fn != "D")
        self.count += 1
        seq = f"S{self.count}"
        row = dict(
            Account=self._account,
            BrokerId=self._broker_id,
            StockID=order.symbol,
            OrderNo=order.order_id,
            Side=order.action,
            Market="0",
            OrdClass="0",
            OrdLot="0",
            Price=str(price),
            Qty="1",
            AfterQty=str(qty),
            TradeDate=self.plan.day.strftime("%Y%m%d"),
            ErrCode="0",
            TimeInForceN="R",
            PriceFlagN="2",
            OrderFunc=fn,
            CNT=seq,
        )
        if fn == "F":
            self.position += LOT if order.action == "B" else -LOT
            trade.order_status.status = "Filled"
            trade.order_status.modified_quantity = 0
            self.fills.append(
                dict(
                    row,
                    MarketNoN="N" + seq,
                    DealQtyN=1,
                    SumQtyN=1,
                    PriceN=price,
                    DealQty="1",
                    ReportTime=self.now().strftime("%H%M%S"),
                    ReportTimeN=self.now().strftime("%H%M%S%f"),
                )
            )
        else:
            self.orders.append(row)
            trade.operations.append(Row(nid=seq, task=task, status="Success"))
            if fn == "D":
                trade.order_status.status = "Cancelled"
                trade.order_status.modified_quantity = 0
        self.emit(
            Row(
                status="Success" if fn != "F" else None,
                task=task,
                order_id=order.order_id,
                seqno=seq,
                symbol=order.symbol,
                action=order.action,
                odd_lot=0,
                order_cond=0,
                quantity=qty,
                price=price,
            )
        )

    def create_order(self, **kwargs):
        side, price = kwargs["action"], kwargs["price"]
        self.calls.append((side, self.elapsed))
        number = "demo" + side + self.plan.symbol
        trade = Row(
            order=Row(**kwargs, order_id=number),
            order_status=Row(status="Submitted", modified_price=price, modified_quantity=1),
            operations=[],
        )
        self.trades[number] = trade
        self._event(trade, "I", price)
        if self.branch != "cancel" and not (self.branch == "residual" and side == "S"):
            self._event(trade, "F", price)
        return trade

    def update_order(self, number, price):
        self.calls.append(("M", self.elapsed))
        trade = self.trades[number]
        trade.order_status.modified_price = price
        self._event(trade, "M", price)
        return trade

    def cancel_order(self, number):
        self.calls.append(("D", self.elapsed))
        trade = self.trades[number]
        self._event(trade, "D", trade.order_status.modified_price)
        return trade

    def now(self):
        return datetime.combine(self.plan.day, time(10), tzinfo=TZ) + timedelta(
            seconds=self.elapsed
        )

    def mono(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds
        self.tick()

    def tick(self):
        p = self.plan
        bid = p.limit if p.case == "A" else step(p.limit, -1, p.day)
        ask = step(bid, 1, p.day)
        price = p.limit
        # C needs both sides of a crossing after the operator arms the run.
        if p.trigger and (self.elapsed <= 0.15 or self.branch == "quiet"):
            price = step(p.trigger, -1, p.day)
        if self.position:
            target, stop, _ = p.exits(p.limit)
            if self.branch in ("profit", "residual"):
                price = target
            elif self.branch == "stop":
                price = stop
        base = dict(
            symbol=p.symbol, exchange="TWSE", simtrade=0, datetime=self.now().time().isoformat()
        )
        self.feed.receive(
            Row(
                **base,
                data_type=1,
                bid_prices=[bid],
                ask_prices=[ask],
                bid_volumes=[1],
                ask_volumes=[1],
            )
        )
        if not self.position or self.branch != "book":
            self.feed.receive(Row(**base, data_type=2, volume=1, close=price))

    def attempt(self, db, *, run="demo", stopped=lambda: False, notify=lambda *args: None):
        broker = Broker(
            _ENUMS, self, self.plan, self._account, {self._account: self._broker_id}, db, clock=self
        )
        broker.low, broker.high = Decimal("7.00"), self.plan.exits(self.plan.limit)[0]
        broker.dt = broker.validate_product()
        broker.zero_witness = True  # simulated operator in the in-memory scenario only
        self.feed = broker.feed = Feed(self.plan, broker.low, broker.high, self)
        # The local double delivers synchronously, without a transport queue.
        self.feed.stream_idle = lambda: True
        self.tick()
        return Attempt(broker, db, run, "offline", stopped, notify)


def rehearse(plan):
    # Offline preview at the ceiling has no authority to dispatch a live order.
    if plan.preset:
        plan = plan.at_ask(plan.limit)
    if plan.day.weekday() >= 5:
        plan = replace(plan, day=plan.day - timedelta(days=plan.day.weekday() - 4))
    results = []
    branches = ("cancel", "profit", "stop", "timeout") + (("quiet",) if plan.trigger else ())
    if plan.expiry == "book":
        branches += ("book",)
    for branch in branches:
        with closing(sqlite3.connect(":memory:")) as con:
            fixture = Scenario(plan, branch)
            attempt = fixture.attempt(Journal(con))
            attempt.execute()
            expected = (
                (["B", "M", "D"] if plan.case == "A" else ["B", "D"])
                if branch == "cancel"
                else ([] if branch == "quiet" else ["B", "S"])
            )
            if (
                not attempt.closed
                or fixture.position
                or fixture.get_trades()
                or [x[0] for x in fixture.calls] != expected
                or (expected and not attempt.callbacks_complete())
                or (
                    expected == ["B", "S"]
                    and attempt.winner != ("timeout" if branch == "book" else branch)
                )
                or ((attempt.timed_book is not None) != (branch == "book"))
            ):
                raise Blocked("離線演練與預期不符，暫停登入。")
            results.append(dict(branch=branch, actions=expected, cost=attempt.cost))
    return results
