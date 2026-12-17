"""Exercise the installed SDK's Python order pipeline over a synthetic in-memory transport."""

from datetime import date
from decimal import Decimal
from importlib import import_module, metadata
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from steamer_card_engine.live_plan import BOOK_DAY, Blocked, Plan, day_preset
from steamer_card_engine.live_journal import Journal
from steamer_card_engine.live_broker import Broker
from steamer_card_engine.live_engine import Attempt
from steamer_card_engine.live_rehearsal import Scenario
from steamer_card_engine.live_signals import Feed


@pytest.mark.parametrize(
    "case,branch,expected",
    [("A", "cancel", "IMD"), ("B", "stop", "II"), ("C", "profit", "II"), ("B", "book", "II")],
)
def test_wire_to_trade_to_actual_python_report_handlers(
    tmp_path, monkeypatch, case, branch, expected
):
    try:
        version = metadata.version("kgisuperpy")
    except metadata.PackageNotFoundError:
        pytest.skip("no local SDK")
    if version != "2.1.4":
        pytest.skip("2.1.4 mapping")
    monkeypatch.chdir(tmp_path)
    import kgisuperpy as sdk
    from kgisuperpy.trading.Order import OrderAPI

    plan = Plan.parse(
        dict(
            station="test",
            case=case,
            symbol="1234",
            limit="10.20",
            trigger="10.10" if case == "C" else None,
            profit=2,
            loss=2,
            hold=10,
            cash=12000,
            budget=500,
            turnover=24000,
            attempts=1,
        ),
        date(2026, 12, 10),
    )
    if branch == "book":
        plan = Plan.parse(day_preset(BOOK_DAY), BOOK_DAY).at_ask(Decimal("11.00"))
    host = Scenario(plan, branch)
    wire = []
    sequence = []

    class IsolatedOrder(OrderAPI):
        def InventorySum(self, unit):
            result = host.InventorySum(unit)
            self._p = host._p
            return result

        def TSECreditInfo(self, symbol):
            result = host.TSECreditInfo(symbol)
            self._Credit = host._Credit
            return result

    class Wire:
        def RetrieveTSECreditInfo(self, branch, kind, symbol):
            assert (branch, kind, symbol) == ("local", 1, plan.symbol)
            sequence.append("credit")
            orders._CreditInfo(json.dumps(host.TSECreditInfo(symbol)[0]))

        def RetrieveWsInventorySum(self, unit, branch, account, symbol):
            assert (unit, branch, account, symbol) == ("B", "local", "demo", "")
            sequence.append("inventory")
            orders._profit(json.dumps(dict(Code="MS0000", Detail=host.InventorySum(unit))))

        def RetriveRequestID(self):
            return str(len(wire) + 1)

        def SetStrategyName(self, *args):
            pass

        def SecurityOrder(
            self,
            rid,
            action,
            lot,
            category,
            firm,
            account,
            symbol,
            side,
            qty,
            price,
            kind,
            sub,
            omni,
            number,
            tif,
        ):
            assert (lot, category, firm, account, symbol, tif) == (
                0,
                0,
                "local",
                "demo",
                plan.symbol,
                0,
            )
            assert kind == 0 and not sub and not omni
            assert all(
                getattr(orders, method).__self__ is orders
                for method in ("create_order", "update_order", "cancel_order")
            )
            fn = {0: "I", 1: "D", 3: "M"}[action]
            if fn == "I":
                assert qty == 1 and number == ""
                sequence.append((side, float(price), host.mono()))
            wire.append(fn)
            seq = "0000" + rid
            # The official examples include an extended CNTN and an eight-digit
            # CNT. The pending callback may be keyed by the extended value.
            extended = "126" + seq if case == "C" else seq
            orders._OnOrderPending(dict(RequestId=rid, CNT=extended, ErrorCode="0"))
            row = dict(
                Account=account,
                BrokerId=firm,
                TradeDate=plan.day.strftime("%Y%m%d"),
                Market="0",
                OrdLot="0",
                OrdClass="0",
                StockID=symbol,
                OrderNo=number or "Q" + rid,
                Side=side,
                OrderFunc=fn,
                Qty="1",
                AfterQty="0" if fn == "D" else "1",
                ErrCode="0",
                ErrMsg="",
                CNT=seq,
                CNTN=extended,
                Price=price,
                PriceFlagN="2",
                TimeInForceN="R",
                ReportTime=host.now().strftime("%H%M%S"),
            )
            orders._OnOrderReport(row)
            if fn == "I" and branch != "cancel":
                orders._OnExecReport(
                    dict(
                        row,
                        OrderFunc="F",
                        MarketNoN="fill" + seq,
                        DealQtyN=1,
                        DealQty="1",
                        PriceN=float(price),
                        SumQtyN="0" if case == "C" else 1,
                        ReportTimeN=host.now().strftime("%H%M%S%f"),
                    )
                )
                host.position += 1000 if side == "B" else -1000
            return 0

    # No network, login, CA or vendor transport initialization.
    if branch == "book":
        # Run the installed query wait loops and projection as well as the order
        # handlers. Only the fake clock and the wire transport are substituted.
        monkeypatch.setattr(
            import_module("kgisuperpy.trading.Order"),
            "time",
            SimpleNamespace(time=host.mono, sleep=host.sleep),
        )
    orders = object.__new__(OrderAPI if branch == "book" else IsolatedOrder)
    orders._Order = Wire()
    orders._account, orders._broker_id = "demo", "local"
    orders._order_report, orders._exec_report = [], []
    orders._cnt, orders._rid, orders._trades, orders._name, orders._deals = {}, {}, {}, {}, {}
    orders._log = SimpleNamespace(info=lambda *args: None)
    orders._show = True  # the state after the SDK completes _update()
    host.Account = host.Order = orders
    with closing(sqlite3.connect(":memory:")) as con:
        db = Journal(con)
        broker = Broker(sdk, host, plan, "demo", {"demo": "local"}, db, clock=host)
        broker.low, broker.high = Decimal("9.10"), Decimal("11.20")
        host.feed = broker.feed = Feed(plan, broker.low, broker.high, host)
        broker.dt = broker.validate_product()
        broker.zero_witness = True
        if branch == "book":
            host.feed.stream_idle = lambda: True
            broker.flat([], preflight=True)
        host.tick()
        attempt = Attempt(broker, db, "synthetic", "offline", lambda: False, lambda *args: None)
        attempt.execute()
        assert "".join(wire) == expected and not db.outstanding()
        assert attempt.closed and attempt.callbacks_complete() and not host.position
        assert not db.proofs("offline")
        if branch == "book":
            assert attempt.timed_book and attempt.winner == "timeout"
            assert sequence[:4] == ["credit", "inventory", "inventory", "credit"]
            assert sequence[5:7] == ["inventory", "credit"] and sequence[8:] == ["inventory"]
            buy, sell = sequence[4], sequence[7]
            assert buy[:2] == ("B", 11.00) and sell[:2] == ("S", 10.85)
            assert 33 <= sell[2] - buy[2] < 40
            assert db.totals("production", BOOK_DAY)["attempts"] == 1


@pytest.mark.parametrize(
    "response",
    [
        "empty",
        "holding",
        "occupied_later",
        "err_later",
        "unknown_page",
        "other_first",
        "credit_conflict",
        "duplicate_credit",
        "late_credit",
        "late_page",
        "empty_timeout",
        "credit_timeout",
        "missing_detail",
        "early_backfill",
        "backfill_timeout",
    ],
)
def test_installed_query_projection_cannot_replace_the_raw_receipts(
    tmp_path, monkeypatch, response
):
    """Exercise the real time-windowed 2.1.4 query functions, never its network transport."""
    from test_live_acceptance import plan

    try:
        version = metadata.version("kgisuperpy")
    except metadata.PackageNotFoundError:
        pytest.skip("no local SDK")
    if version != "2.1.4":
        pytest.skip("2.1.4 mapping")
    monkeypatch.chdir(tmp_path)
    import kgisuperpy as sdk

    module = import_module("kgisuperpy.trading.Order")
    p = plan()
    host = Scenario(p, "profit")
    host.position = 1000
    holding = host.InventorySum("B")[0]
    good = host.TSECreditInfo(p.symbol)[0]
    # Replace only the SDK module's clock. The test process keeps its own real time.
    monkeypatch.setattr(
        module,
        "time",
        SimpleNamespace(
            time=host.mono, sleep=lambda delay: setattr(host, "elapsed", host.elapsed + delay)
        ),
    )
    orders = object.__new__(module.OrderAPI)

    class Wire:
        def ReceiveSReport(self, branch, account):
            assert (branch, account) == ("local", "demo")
            # Deliberately no backfill messages.

        def RetrieveTSECreditInfo(self, branch, kind, symbol):
            assert (branch, kind, symbol) == ("local", 1, p.symbol)
            if response == "credit_timeout":
                return
            orders._CreditInfo(json.dumps(good))
            if response in {"credit_conflict", "duplicate_credit"}:
                orders._CreditInfo(
                    json.dumps(dict(good, DTCode="N") if response == "credit_conflict" else good)
                )

        def RetrieveWsInventorySum(self, unit, branch, account, symbol):
            assert (unit, branch, account, symbol) == ("B", "local", "demo", "")
            if response == "empty_timeout":
                return
            rows = {"holding": [holding], "other_first": [dict(holding, Symbol="2345")]}.get(
                response, []
            )
            orders._profit(json.dumps(dict(Code="MS0000", Detail=rows)))
            if response in {"occupied_later", "other_first"}:
                orders._profit(json.dumps(dict(Code="MS0000", Detail=[holding])))
            if response == "err_later":
                orders._profit(json.dumps(dict(Code="ERR", Detail=[])))
            if response == "unknown_page":
                orders._profit(json.dumps(dict(Detail=[])))
            if response == "missing_detail":
                orders._profit(json.dumps(dict(Code="MS0000")))

    orders._Order = Wire()
    orders._account, orders._broker_id = "demo", "local"
    orders._order_report, orders._exec_report, orders._trades = [], [], {}
    orders._show = response != "early_backfill"
    if response == "backfill_timeout":
        orders._update()
        assert orders._show is True and host.mono() >= 5
    host.Order = host.Account = orders
    with closing(sqlite3.connect(":memory:")) as con:
        journal = Journal(con)

        def read():
            b = Broker(sdk, host, p, "demo", {"demo": "local"}, journal, clock=host)
            b.zero_witness = response != "backfill_timeout"
            assert b.validate_product() == "Y"
            qty = b.inventory()
            if response == "late_credit":
                orders._CreditInfo(json.dumps(dict(good, DTCode="N")))
            if response == "late_page":
                orders._profit(json.dumps(dict(Code="MS0000", Detail=[holding])))
            b.check_working()
            return qty

        if response in {"empty", "holding", "other_first"}:
            assert read() == (0 if response == "empty" else 1000)
        else:
            with pytest.raises(
                Blocked,
                match={
                    "empty_timeout": "庫存回覆",
                    "credit_timeout": "信用查詢",
                    "missing_detail": "完整明細",
                }.get(response),
            ):
                read()
        assert not host.calls and not journal.outstanding()
