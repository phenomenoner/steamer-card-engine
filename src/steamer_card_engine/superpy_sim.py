"""Credential-free simulation boundary. No broker client, socket or credential loader.

Quote records and broker reports use a *subset* of SuperPy fields. Quantities on
our synthetic Common order/report channel are lots. Real report units/IDs need
separate confirmation. Only correlated replies may change the position ledger.
"""

from copy import deepcopy
from dataclasses import replace
from datetime import time
from decimal import Decimal

from . import superpy_contract as contract
from . import workshop_v3_ledger as ledger
from .card_program import ProgramError, digest


def _fail(detail):
    raise ProgramError("SUPERPY_RECONCILE", "broker", detail + "，請停止新增委託並核對回報。")


class QuoteDecoder:
    """Use only the updated group. Never join across a session, generation or market."""

    def __init__(self):
        self.totals = {}
        self.scope = None

    def feed(self, raw, *, day, generation):
        scope = (day, generation)
        if self.scope and scope < self.scope:
            return None
        if scope != self.scope:
            self.totals.clear()
            self.scope = scope
        venue = raw["exchange"]
        symbol = raw["symbol"]
        if venue not in {"TWSE", "OTC", "TWSEOdd", "OTCOdd"} or raw.get("simtrade") != 0:
            return None
        at = raw["datetime"]
        clock = time.fromisoformat(at)
        key = (venue, symbol)
        if raw["data_type"] == 3:
            volume = raw["total_volume"]
            if type(volume) is int and volume >= 0:
                self.totals[key] = (clock, volume)
            return None
        if raw["data_type"] != 2 or type(raw["volume"]) is not int or raw["volume"] <= 0:
            return None
        price = Decimal(str(raw["close"]))
        if not price.is_finite() or price <= 0:
            return None
        if venue.endswith("Odd"):
            return {"odd_price": str(price), "shares": raw["volume"]}
        quote = {"price": str(price), "lots": raw["volume"]}
        prior = self.totals.pop(key, None)
        if prior and prior[0] == clock:
            quote.update(total=prior[1], total_at=at)
        return quote


def inventory(rows):
    result = []
    for row in rows:
        available = min(row["NETQTY0"], row["SALEQTY0"])
        if type(available) is not int or available < 0:
            _fail("庫存股數無效")
        if available >= 1000:
            result.append(
                dict(symbol=row["Symbol"], lots=available // 1000, basis=row["AVG_PRICE0"], **row["local"])
            )
    return result


def dataset(source):
    from .smart_replay import dataset as smart
    from .workshop_sources import synthetic

    base = smart() if source == contract.SMART else synthetic()
    events = []
    for frame in base.frames:
        event = dict(frame)
        raw = []
        at = frame["at"]
        if "13:25" <= at < "13:30":
            event.update(trial=True, label="收盤前試撮，不能當成正式成交")
        for symbol, quote in event.pop("quotes", {}).items():
            common = dict(symbol=symbol, exchange="TWSE", datetime=at, simtrade=int(event.get("trial", False)))
            if "total" in quote:
                raw.append(dict(**common, data_type=3, total_volume=quote["total"]))
            raw.append(dict(**common, data_type=2, close=quote["price"], volume=quote["lots"]))
        if "odd_price" in event:
            raw.append(
                dict(
                    symbol="DEMO-A",
                    exchange="TWSEOdd",
                    datetime=at,
                    simtrade=0,
                    data_type=2,
                    close=event.pop("odd_price"),
                    volume=10,
                )
            )
        if raw:
            event["SWQuote"] = raw
        if "positions" in event:
            event["InventorySum"] = [
                dict(
                    Symbol=r["symbol"],
                    NETQTY0=r["lots"] * 1000,
                    SALEQTY0=r["lots"] * 1000,
                    AVG_PRICE0=r["basis"],
                    local={k: v for k, v in r.items() if k not in {"basis", "lots", "symbol"}},
                )
                for r in event.pop("positions")
            ]
        events.append(event)
    return replace(
        base,
        source=source,
        title=contract.SOURCES[source],
        frames=tuple(events),
        source_hash=digest([contract.RULES, source, base.source_hash, events]),
        description="本機 SuperPy 介面模擬，使用合成行情及委託、成交回報。未連線券商。",
    )


def attach(book, day, symbols):
    book["superpy"] = {
        "revision": contract.RULES,
        "day": day,
        "symbols": sorted(symbols),
        "orders": {},
        "reports": [],
        "quotes": 0,
        "odd_quotes": 0,
        "inventory_rows": 0,
    }


def read_frame(book, raw):
    if "superpy" not in book or {"quotes", "positions", "odd_price"}.intersection(raw):
        _fail("缺少模擬帳本或行情未經介面解碼")
    wire = book["superpy"]
    if wire["revision"] != contract.RULES:
        _fail("模擬介面規格已變更")
    frame = dict(raw)
    day = frame.get("day", wire["day"])
    wire["day"] = day
    decoder = QuoteDecoder()
    if "InventorySum" in frame:
        frame["positions"] = inventory(frame.pop("InventorySum"))
        wire["inventory_rows"] += len(frame["positions"])
    for event in frame.pop("SWQuote", ()):
        if event["symbol"] not in wire["symbols"] or event["datetime"] != frame["at"]:
            _fail("行情商品或時點與合成事件不符")
        decoded = decoder.feed(event, day=day, generation=frame.get("generation", 0))
        if not decoded:
            continue
        if "odd_price" in decoded:
            if event["symbol"] == "DEMO-A":
                frame["odd_price"] = decoded["odd_price"]
                wire["odd_quotes"] += 1
        else:
            frame.setdefault("quotes", {})[event["symbol"]] = decoded
            wire["quotes"] += 1
    return frame


def _scope(book, order, number):
    return dict(
        BrokerId="SIM",
        Account="shared" if book["mode"] == "shared" else order["instance"],
        TradeDate=book["superpy"]["day"],
        OrderNo=number,
        StockID=order["symbol"],
        Side=order["side"],
        OrdLot="0",
        OrdClass="0",
    )


class SimulatedOrder:
    """Local test double. Keep the SDK method boundary separate from account updates."""

    def __init__(self, scope):
        self.scope = scope

    def confirm_change(self, *, remaining, at, price):
        row = {
            **self.scope,
            "OrderFunc": "Cancel" if price is None else "UpdatePrice",
            "AfterQty": 0 if price is None else remaining,
            "ReportTimeN": at,
            "ErrCode": "0",
        }
        if price is not None:
            row["Price"] = price
        return row

    def create_order(self, *, action, symbol, qty, price, time_in_force, order_cond, odd_lot, name):
        contract.check_name(name)
        if (
            action not in {"Buy", "Sell"}
            or order_cond != "CASH"
            or odd_lot != "Common"
            or time_in_force not in {"ROD", "IOC"}
            or type(qty) is not int
            or qty <= 0
        ):
            _fail("模擬委託種類或數量無效")
        return {
            **self.scope,
            "StockID": symbol,
            "Side": action.lower(),
            "OrderFunc": "New",
            "Qty": qty,
            "AfterQty": qty,
            "Price": price,
            "ErrCode": "0",
            "TimeInForceN": "T" if time_in_force == "IOC" else "R",
        }


def submit(book, order, *, tif="ROD"):
    if "superpy" not in book:
        return ledger.submit(book, order)
    wire = book["superpy"]
    if order["side"] not in ("buy", "sell") or order["symbol"] not in wire["symbols"] or tif not in ("IOC", "ROD"):
        _fail("商品、方向或委託效期不支援")
    contract.check_price(order["price"], "order.price", wire["day"])
    ledger.validate_submission(book, order)
    day, _, clock = order["at"].rpartition(" ")
    if day and day != wire["day"]:
        _fail("委託日期不符合模擬交易日")
    if tif == "IOC" and not time(9) <= time.fromisoformat(clock) < time(13, 25):
        _fail("模擬 IOC 僅接受盤中逐筆交易時段")
    oid = order["id"]
    request = dict(
        action="Buy" if order["side"] == "buy" else "Sell",
        symbol=order["symbol"],
        qty=order["lots"],
        price=str(order["price"]),
        time_in_force=tif,
        order_cond="CASH",
        odd_lot="Common",
        name=contract.order_name(oid),
    )
    old = wire["orders"].get(oid)
    if old:
        if old["request"] != request:
            _fail("相同意圖內容不一致")
        return ledger.submit(book, order)
    contract.check_name(request["name"])
    # Mapping lives in the serialized full-id -> request record, including after restart.
    if any(entry["request"]["name"] == request["name"] for entry in wire["orders"].values()):
        _fail("策略代號碰撞，無法辨認委託")
    # The mock accepts new requests synchronously. Acknowledgement reserves funds but never fills.
    scope = _scope(book, order, "S" + digest([wire["day"], oid])[:16])
    response = SimulatedOrder(scope).create_order(**request)
    if (
        not response
        or response.get("ErrCode") != "0"
        or response.get("OrderFunc") != "New"
        or any(response.get(k) != v for k, v in scope.items())
        or response.get("Qty") != order["lots"]
        or response.get("TimeInForceN") != ("T" if tif == "IOC" else "R")
        or response.get("AfterQty") != order["lots"]
        or response.get("Price") != request["price"]
    ):
        _fail("委託未獲確認或與回報內容不符")
    result = ledger.submit(book, order)
    wire["orders"][oid] = dict(scope=scope, request=request)
    wire["reports"].append(dict(kind="OrderReport", id=oid, row=response))
    return result


def receive(book, oid, row):
    """Consume a simulated execution once, including after a JSON restart."""
    wire = book["superpy"]
    mapping = wire["orders"].get(oid)
    if not mapping or any(row.get(k) != v for k, v in mapping["scope"].items()):
        _fail("成交回報與原委託不符")
    seq = row.get("MarketNoN")
    if not isinstance(seq, str) or not seq.strip():
        _fail("缺少成交識別")
    key = "exec-" + digest([mapping["scope"], seq])
    if key in book["effects"]:
        previous = next(r for r in wire["reports"] if r.get("effect") == key)
        if previous["row"] != row:
            _fail("相同成交識別的內容不一致")
        return deepcopy(book["effects"][key]["result"])
    order = book["orders"][oid]
    qty = row.get("DealQtyN")
    if (
        type(qty) is not int
        or not 0 < qty <= order["remaining_lots"]
        or type(row.get("SumQtyN")) is not int
        or row["SumQtyN"] != order["filled_lots"] + qty
    ):
        _fail("成交數量、累計量或順序不符")
    if row.get("OrderFunc") != "F" or not row.get("ReportTimeN") or not row.get("PriceN"):
        _fail("缺少成交價、時間或成交類型")
    contract.check_price(row["PriceN"], "report.PriceN", mapping["scope"]["TradeDate"])
    try:
        result = ledger.fill(book, oid, key, qty, row["PriceN"], row["ReportTimeN"])
    except ValueError as error:
        _fail(f"成交回報未通過帳本核對 ({error})")
    wire["reports"].append(dict(kind="ExecReport", id=oid, effect=key, row=deepcopy(row)))
    return result


def fill(book, oid, fill_id, lots, price, at):
    if "superpy" not in book:
        return ledger.fill(book, oid, fill_id, lots, price, at)
    wire = book["superpy"]
    scope = wire["orders"][oid]["scope"]
    row = {
        **scope,
        "MarketNoN": fill_id,
        "OrderFunc": "F",
        "PriceN": price,
        "DealQtyN": lots,
        "SumQtyN": book["orders"][oid]["filled_lots"] + lots,
        "ReportTimeN": at,
    }
    return receive(book, oid, row)


def _change(book, oid, receipt, at, price=None):
    wire = book.get("superpy")
    if wire is not None:
        if oid not in wire["orders"]:
            _fail("查無原始模擬委託")
        if price is not None:
            contract.check_price(price, "order.price", wire["day"])
    duplicate = receipt in book["effects"]
    if wire is not None and not duplicate:
        scope = wire["orders"][oid]["scope"]
        remaining = book["orders"][oid]["remaining_lots"]
        row = SimulatedOrder(scope).confirm_change(remaining=remaining, at=at, price=price)
        if (
            not row
            or row.get("ErrCode") != "0"
            or any(row.get(k) != v for k, v in scope.items())
            or row.get("OrderFunc") != ("Cancel" if price is None else "UpdatePrice")
            or row.get("AfterQty") != (0 if price is None else remaining)
            or row.get("Price") != price
            or row.get("ReportTimeN") != at
        ):
            _fail("改價或撤單未獲正確確認")
    result = (
        ledger.cancel(book, oid, receipt, at) if price is None else ledger.amend(book, oid, receipt, price, at)
    )
    if wire is not None and not duplicate:
        wire["reports"].append(dict(kind="OrderReport", id=oid, row=row))
    return result


def cancel(book, oid, receipt, at):
    return _change(book, oid, receipt, at)


def amend(book, oid, receipt, price, at):
    return _change(book, oid, receipt, at, price)


def evidence(book):
    wire = book["superpy"]
    return {
        "target": contract.TARGET,
        "revision": wire["revision"],
        "live": False,
        "quotes": wire["quotes"],
        "odd_quotes": wire["odd_quotes"],
        "inventory_rows": wire["inventory_rows"],
        "submitted": len(wire["orders"]),
        "order_reports": sum(r["kind"] == "OrderReport" for r in wire["reports"]),
        "exec_reports": sum(r["kind"] == "ExecReport" for r in wire["reports"]),
    }
