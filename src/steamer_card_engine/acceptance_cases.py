"""Repeatable R0/R2 and isolated order lifecycle probes. No credentials or broker calls."""

import inspect
import json
import re
from collections import Counter
from copy import deepcopy
from datetime import datetime
from importlib import metadata
from hashlib import sha256
from pathlib import Path

from . import superpy_contract as contract, superpy_sim as sim
from . import workshop_v3_ledger as ledger
from .card_program import ProgramError
from .taiwan_market import session_phase, SessionPhase
from .workshop_market import WorkshopMarket
from .workshop_v3_plan import PROFILE_SCHEMA, builtin_decks, compile_batch
from .workshop_v3_runtime import advance_simulation, new_simulation

SDK_VERSION = "2.1.4"


def sdk_request(request, sdk):
    """Convert an internal cash/board-lot request to SDK types without dispatching."""
    contract.check_name(request["name"])
    if (
        request["order_cond"] != "CASH"
        or request["odd_lot"] != "Common"
        or type(request["qty"]) is not int
        or request["qty"] <= 0
    ):
        raise ValueError("unsupported order")
    contract.check_price(request["price"], "order.price")
    return {
        **request,
        "action": {"Buy": sdk.Action.Buy, "Sell": sdk.Action.Sell}[request["action"]],
        "time_in_force": {"ROD": sdk.TimeInForce.ROD, "IOC": sdk.TimeInForce.IOC}[request["time_in_force"]],
        "price": float(request["price"]),
        "order_cond": sdk.OrderCond.CASH,
        "odd_lot": sdk.OddLot.Common,
    }


def contract_check(r, requests):
    """Verify installed wheel surfaces. Only bind methods, never create a broker session."""
    try:
        ver = metadata.version("kgisuperpy")
    except metadata.PackageNotFoundError:
        r.check("C08.sdk", "SDK 契約", None, "缺少 kgisuperpy 2.1.4，請使用驗收中心開發環境。", "sdk")
        return False
    if ver != SDK_VERSION:
        r.check("C08.sdk", "SDK 版本", False, "目前只核對 2.1.4，請重新確認環境。", "sdk")
        return False
    r.stage("R0", "載入 SDK 並核對方法與列舉，未登入")
    import kgisuperpy as sdk
    from kgisuperpy.trading.Order import OrderAPI
    from kgisuperpy.Quote_sw import SWQuote

    r.manifest["sdk"] = ver
    r.manifest["sdk_files"] = {
        p.name: sha256(p.read_bytes()).hexdigest()
        for p in Path(sdk.__file__).parent.rglob("*")
        if p.suffix in (".pyd", ".dll") or p.name in ("main.py", "Order.py", "Quote_sw.py")
    }
    inspect.signature(sdk.login).bind(person_id=None, person_pwd=None, simulation=True)
    for method, args in [
        (OrderAPI.update_order, dict(order_id="fixture", price=100)),
        (OrderAPI.cancel_order, dict(order_id="fixture")),
        (OrderAPI.OrderReport, {}),
        (OrderAPI.ExecReport, {}),
        (OrderAPI.InventorySum, {}),
        (OrderAPI.set_event, dict(event=None)),
        (SWQuote.set_cb, dict(callback=None)),
        (SWQuote.set_event, dict(callback=None)),
        (SWQuote.subscribe, dict(symbol="fixture", odd=False)),
        (SWQuote.get_subscriptions, {}),
    ]:
        inspect.signature(method).bind(None, **args)
    for req in requests:
        inspect.signature(OrderAPI.create_order).bind(None, **sdk_request(req, sdk))
    for bad in ["x" * 17, "paper-id", "中文"]:
        try:
            sdk_request(dict(requests[0], name=bad), sdk)
        except ProgramError:
            continue
        raise ValueError("invalid tag accepted")
    r.check(
        "C08.sdk",
        "SDK 版本、方法、列舉與新單格式",
        True,
        f"已載入 {ver}。{len(requests)} 筆合成請求符合簽名，3 個非法短碼均拒絕。尚未傳給券商。",
        "sdk",
    )
    return True


def batch(deck, data, copies=1):
    profile = dict(
        schema=PROFILE_SCHEMA,
        id="acceptance",
        name="驗收",
        source=data.source,
        account_mode="independent",
        sharing=True,
        instances=[dict(id=f"item{i}", deck_id=deck["id"], deck_version=1, overrides={}) for i in range(copies)],
    )
    return compile_batch(profile, lambda *_: deck, data.info())


def replay(r):
    data = sim.dataset(contract.SMART)
    r.manifest["source_hash"] = data.source_hash
    requests = []
    modes = Counter()
    bad = []
    for deck in builtin_decks():
        key = deck["id"]
        if not key.startswith("tw-"):
            continue
        r.guard()
        p = batch(deck, data)
        state = advance_simulation(p, data, new_simulation(p, data), len(data.frames))
        wire = state["ledger"]["superpy"]
        mode = p["members"][0]["broker"]["mode"]
        modes[mode] += 1
        req = [o["request"] for o in wire["orders"].values()]
        requests.extend(req)
        info = sim.evidence(state["ledger"])
        valid = (
            state["status"] == "completed"
            and state["brokerMutations"] == 0
            and (bool(req) == (mode == "cash_order"))
            and not any(o["remaining_lots"] for o in state["ledger"]["orders"].values())
        )
        if not valid:
            bad.append(key)
        r.event(
            "deck",
            deck=key,
            mode=mode,
            submitted=len(req),
            confirmed=info["order_reports"],
            fills=info["exec_reports"],
            valid=valid,
        )
        for oid, record in wire["orders"].items():
            r.event("sim_request", deck=key, intent=oid, **record["request"])
        for row in wire["reports"]:
            r.event("sim_report", deck=key, intent=row["id"], kind=row["kind"], report=row["row"])
        r.reconcile["examples"][key] = {**info, "state": state["status"]}
    names = [q["name"] for q in requests]
    invalid = sum(not re.fullmatch("[A-Za-z0-9]{1,16}", v) for v in names)
    count = sum(modes.values())
    r.check(
        "C01.sim",
        "智慧單全流程",
        not bad and modes == {"cash_order": 22, "local": 7, "odd_preview": 1},
        f"{count} 組，{len(requests)} 筆模擬委託。異常 {','.join(bad) or '無'}。",
    )
    r.check(
        "C08.name",
        "策略代號",
        not invalid and len(set(names)) == len(names) == 35,
        f"檢查 {len(names)} 筆，格式不符 {invalid} 筆，重複 {len(names) - len(set(names))} 筆。",
    )
    return requests


def recovery(r):
    m = WorkshopMarket()
    q = {"A": {"price": 100, "lots": 1}}
    m.feed(dict(kind="trade", at="09:01", generation=1, quotes=q))
    m.feed(dict(kind="reset", at="09:02", generation=2))
    m.feed(dict(kind="trade", at="09:03", generation=1, quotes=q))
    stale = m.quotes("09:03")
    m.feed(dict(kind="trade", at="09:04", generation=2, quotes=q))
    r.check(
        "D01.generation",
        "復線前後的資料世代",
        not stale and bool(m.quotes("09:04")),
        "拒絕舊世代，收到新世代成交才恢復。",
    )
    book = ledger.create_ledger("shared", ["a", "b"], "200000")
    sim.attach(book, "2026-12-09", ["DEMO-A"])
    first = dict(id="intent-A", symbol="DEMO-A", instance="a", price="100", side="buy", at="09:01", lots=2)
    sim.submit(book, first)
    oid = first["id"]
    before = deepcopy(book)
    try:
        sim.submit(book, {**first, "instance": "b", "id": "intent-B", "lots": 1})
    except ValueError:
        pass
    r.check(
        "D05.reserve",
        "兩組競用同一份現金",
        book == before and book["accounts"]["shared"]["reserved_cash"] == "200000",
        "首組已保留 20 萬，第二組不得超用。",
    )
    sim.amend(book, oid, "amend", "99", "09:02")
    sim.fill(book, oid, "trade-1", 1, "99", "09:03")
    row = book["superpy"]["reports"][-1]["row"]
    reference = deepcopy(book)
    sim.cancel(reference, oid, "cancel", "09:04")
    resumed = json.loads(json.dumps(book))
    sim.receive(resumed, oid, row)
    conflict = False
    try:
        sim.receive(resumed, oid, {**row, "DealQtyN": 2})
    except ProgramError:
        conflict = True
    r.check("D02.duplicate", "重複與矛盾成交", resumed == book and conflict, "重複僅入帳一次，矛盾回報不改資源。")
    sim.submit(resumed, first)
    r.check("D04.retry", "重送同一意圖", resumed == book, "恢復後原始委託不重送，確認與短碼映射保留。")
    sim.cancel(resumed, oid, "cancel", "09:04")
    r.reconcile["order_control"] = sim.evidence(resumed)
    r.check("D03.restore", "帳本序列化恢復", resumed == reference, "部分成交後還原再撤餘，與不中斷結果逐欄比較。")
    r.check(
        "C06.lifecycle",
        "新單、改價、部分成交及撤餘",
        [e["row"]["OrderFunc"] for e in resumed["superpy"]["reports"]] == ["New", "UpdatePrice", "F", "Cancel"]
        and resumed["accounts"]["shared"]["reserved_cash"] == "0",
        "4 筆模擬回報，保留資金全部釋放。",
    )
    stamp = datetime.fromisoformat("2026-12-09T13:25")
    days = frozenset([stamp.date()])
    r.check(
        "D07.phase",
        "收盤與休市邊界",
        session_phase(stamp, contract.BOARD_LOT, days) == SessionPhase.CLOSING_TRIAL
        and session_phase(stamp, contract.BOARD_LOT, frozenset()) == SessionPhase.CLOSED,
        "採固定測試日曆，未驗真實交易日。",
    )
    d = sim.dataset(contract.SMART)
    graph = next(g for g in builtin_decks() if g["id"] == "tw-c13")
    plan = batch(graph, d, 2)
    state = advance_simulation(plan, d, new_simulation(plan, d), 3)
    r.check(
        "D06.share",
        "行情訂閱共用",
        state["subscription_owners"].get("DEMO-A") == ["item0", "item1"],
        "兩個策略實例共用一個模擬標的，分開管理帳本。",
    )
    risk = next(g for g in builtin_decks() if g["id"] == "tw-c30")
    plan = batch(risk, d)
    state = advance_simulation(plan, d, new_simulation(plan, d), len(d.frames))
    alerts = state["instances"]["item0"]["nodes"]["alert"]["alerts"]
    r.check(
        "D09.alert",
        "失聯與待核對提醒",
        bool(alerts) and not state["ledger"]["orders"],
        f"合成情境共記錄 {len(alerts)} 筆本機提醒，無委託。",
    )


def rejected(code, action):
    try:
        action()
    except ProgramError as error:
        return error.code == code
    return False


def report_fixtures(r):
    """Adversarial query snapshots, kept separate from evidence gathered during login."""
    from types import SimpleNamespace
    from .acceptance_matching import EventBuffer, ReportIndex

    day = "20260105"
    order = dict(Account="mock-a", BrokerId="mock-b", TradeDate=day, Market="0", OrdLot="0",
                 OrderNo="0000X", CNT="000001", StockID="DEMO-A", Side="B", OrdClass="0",
                 OrderFunc="I", ErrCode="0", AfterQty="2", Price="100")
    first = dict(order, OrderFunc="F", MarketNoN="01", DealQtyN=1, PriceN=100, SumQtyN=1)
    second = dict(first, MarketNoN="02", SumQtyN=2)
    event = SimpleNamespace(task="Deal", status=None, order_id=order["OrderNo"], seqno=order["CNT"],
                            symbol=order["StockID"], action="B", odd_lot=0, order_cond=0, quantity=1, price=100)

    def observe(rows, previous=None):
        buffered = EventBuffer()
        buffered.receive(event)
        index = ReportIndex(order["Account"], order["BrokerId"], day)
        summary = index.ingest([order], rows, previous)
        return index, summary, buffered.finish(index)

    before, _, waiting = observe([])
    opening, unique, matched = observe([first], before)
    collision, _, collided = observe([first, dict(first, Account="mock-c")])
    _, _, still_ambiguous = observe([first], collision)
    _, _, stale = observe([dict(first, TradeDate="20260102")])
    attribution = (waiting["pending"] == matched["matched"] == collided["ambiguous"] ==
                   still_ambiguous["ambiguous"] == 1 and not stale["matched"])
    r.check("C07.synthetic", "模擬回調歸屬", attribution,
            "核對先到回調、晚到查詢、跨帳戶同號、期初衝突及不同交易日。未連線券商。")
    r.guard()
    complete, clean, _ = observe([second, first, first], opening)
    _, lost, _ = observe([second], complete)
    _, changed, _ = observe([first, dict(first, PriceN=101)])
    _, excessive, _ = observe([first, second, dict(second, MarketNoN="03", SumQtyN=3)])
    reconciliation = (unique["matched"] == 1 and clean["matched"] == clean["unique_fills"] == 2
                      and clean["duplicates"] == clean["replayed"] == lost["lost"] == 1
                      and changed["conflicts"] == excessive["conflicts"] == 1
                      and changed["matched"] == excessive["matched"] == 0)
    r.check("D02.synthetic", "模擬查詢與逐筆成交對帳", reconciliation,
            "核對同價同量不同序號、重複、亂序、漏報、同序異價及超量。未寫入策略帳本。")
    r.reconcile["synthetic_reports"] = {
        "attribution": attribution, "reconciliation": reconciliation,
        "distinct_fills": clean["unique_fills"], "duplicates": clean["duplicates"],
        "replayed": clean["replayed"], "lost": lost["lost"], "ambiguous": collided["ambiguous"],
        "conflicts": changed["conflicts"] + excessive["conflicts"],
    }


def boundaries(r):
    from .paper_authority import Context, PaperAuthority
    from .workshop_v3_runtime import control_simulation
    from dataclasses import replace

    source = Path(__file__).resolve().parents[2] / "examples/offline/tw-paper-authority.json"
    fixture = json.loads(source.read_bytes())
    r.manifest["paper_fixture"] = sha256(source.read_bytes()).hexdigest()
    scope = Context.read(fixture["context"])
    gate = PaperAuthority(scope, fixture["ttl_ms"])
    at = datetime.fromisoformat(fixture["preview_at"])
    request = fixture["request"]
    limit = rejected("PAPER_NOTIONAL_EXCEEDED", lambda: gate.preview({**request, "shares": 3000}, at))
    ticket = gate.preview(request, at)
    gate.replace(replace(scope, account="paper-b"), at)
    gate.replace(scope, at)
    stale = rejected("STALE_PREVIEW", lambda: gate.confirm(ticket.id, scope.operator, at))
    r.check("C09.generation", "切帳與舊預檢", stale, "同一帳戶切出再切回，原確認必須作廢。")
    gate.replace(replace(scope, mode="observe"), at)
    denied = rejected("PAPER_AUTHORITY_REQUIRED", lambda: gate.preview({**request, "id": "new"}, at))
    r.check("C04.observe", "唯讀權限隔離", denied, "紙上帳戶切為觀察模式，不接受交易預覽。")
    data = sim.dataset(contract.SMART)
    deck = next(g for g in builtin_decks() if g["id"] == "tw-c01")
    p = batch(deck, data)
    state = advance_simulation(p, data, new_simulation(p, data), 3)
    control_simulation(p, data, state, "stop")
    advance_simulation(p, data, state, 64)
    r.check(
        "D08.stop",
        "金額上限及緊急停止",
        limit and state["status"] == "stopped" and not state["ledger"]["orders"],
        "超過固定測例上限應拒絕，停止後再推進不產生新單。",
    )
    price = rejected("SUPERPY_PRICE_STEP", lambda: contract.check_price("102.1", "price"))
    contract.check_price("102.5", "price")
    r.check("C03.tick", "普通股價格級距", price, "驗證普通股模擬限價 102.5，拒絕 102.1。")
    info = r.reconcile["examples"]
    r.check(
        "C02.stream",
        "整張及零股分流",
        info["tw-c22"]["odd_quotes"] == 1 and not info["tw-c22"]["submitted"] and info["tw-c01"]["quotes"] > 0,
        "零股樣本只預覽，不觸發整張委託。",
    )
    pos = sim.inventory([dict(Symbol="DEMO-A", NETQTY0=3400, SALEQTY0=1900, AVG_PRICE0=50, local={})])
    r.check(
        "C05.available",
        "庫存股數及可賣張數",
        len(pos) == 1 and pos[0]["lots"] == 1,
        "持有 3400 股、可賣 1900 股，模擬整張可用量應為 1 張。",
    )
    order_count = sum(row["submitted"] for row in info.values())
    acknowledgements = sum(row["order_reports"] for row in info.values())
    fills = sum(row["exec_reports"] for row in info.values())
    r.check(
        "C07.reports",
        "委託與成交分別計數",
        (order_count, acknowledgements, fills) == (35, 42, 37)
        and info["tw-c14"]["exec_reports"] == 0
        and info["tw-c14"]["submitted"] == 1,
        f"合成新單 {order_count}、委託回報 {acknowledgements}、成交回報 {fills}。含觸發未成交案例。",
    )


def process_recovery(r):
    """A fresh interpreter consumes serialized, synthetic program state. No login or credentials."""
    import subprocess
    import sys
    import os

    data = sim.dataset(contract.SMART)
    graph = next(g for g in builtin_decks() if g["id"] == "tw-c13")
    plan = batch(graph, data)
    expected = advance_simulation(plan, data, new_simulation(plan, data), 64)
    # Save before the order, before the first execution and after a partial fill.
    for cursor in (5, 6, 7):
        r.guard()
        checkpoint = advance_simulation(plan, data, new_simulation(plan, data), cursor)
        result = subprocess.run(
            [sys.executable, "-B", "-P", "-m", "steamer_card_engine.acceptance_cases"],
            input=json.dumps([plan, checkpoint]).encode("utf8"),
            capture_output=True,
            timeout=20,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        )
        actual = json.loads(result.stdout)
        same = all(
            actual[k] == expected[k] for k in ("ledger", "instances", "status", "cursor", "brokerMutations")
        )
        r.event("resume", cursor=cursor, identical=same, orders=len(checkpoint["ledger"]["orders"]))
        if not same:
            r.check("D03.process", "跨程序恢復", False, f"第 {cursor} 幀還原後的帳本或策略狀態不同。")
            return
    r.check(
        "D03.process", "跨程序恢復", True, "委託前、待成交、部分成交後交由新 Python 程序接續，結果與基準一致。"
    )


if __name__ == "__main__":
    import sys

    plan, state = json.load(sys.stdin.buffer)
    result = advance_simulation(plan, sim.dataset(contract.SMART), state, 64)
    sys.stdout.buffer.write(json.dumps(result).encode("utf8"))
