"""Operator-entered session. Private inputs stay in the worker and its isolated native prompts."""

from __future__ import annotations
from collections import Counter, deque
from datetime import datetime, time as clock
from decimal import Decimal, InvalidOperation
from threading import Event, Lock
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from .acceptance_report import TZ, StopRun
from .acceptance_matching import EventBuffer, ReportIndex, identifier
from .superpy_sim import QuoteDecoder


def prompt(r, options=None):
    # Tcl objects must never be finalized by a Python thread running SDK callbacks.
    r.guard()
    limit = max(0, 900 - (time.monotonic() - r.started))
    child = subprocess.run(
        [sys.executable, "-I", "-B", str(Path(__file__).with_name("acceptance_prompt.py"))],
        input=json.dumps(dict(options=options, timeout=limit)).encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=r.folder,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=limit + 5,
        check=True,
    )
    r.guard()
    answer = json.loads(child.stdout)
    if answer is None:
        raise StopRun()
    return answer


def login_form(r):
    return prompt(r)


def select_account(r, accounts):
    labels = [
        f"{i}.  分公司 {broker or '—'}    證券帳號 {account}"
        for i, (account, broker) in enumerate(accounts.items(), 1)
    ]
    index = prompt(r, labels)
    if type(index) is not int or not 0 <= index < len(labels):
        raise ValueError("invalid account selection")
    return list(accounts)[index]


def records(frame):
    if hasattr(frame, "to_dict"):
        frame = frame.to_dict(orient="records")
    if not isinstance(frame, list) or not all(isinstance(row, dict) for row in frame):
        raise ValueError("unrecognized table")
    return frame


def quantity(x):
    try:
        v = Decimal(str(x))
        return v.is_finite() and v >= 0 and v == int(v)
    except (ValueError, InvalidOperation):
        return False


def scoped_rows(rows, method, account, accounts):
    branch_field = "BrokerID" if method == "InventorySum" else "BrokerId"
    selected = []
    counts = Counter()
    for row in rows:
        number = identifier(row.get("Account"))
        broker = identifier(row.get(branch_field))
        if not number or not broker:
            counts["unidentified"] += 1
        elif identifier(accounts.get(number)) != broker:
            counts["conflict"] += 1
        elif number != account:
            counts["other"] += 1
        else:
            selected.append(row)
    return selected, dict(
        received=len(rows),
        selected=len(selected),
        other=counts["other"],
        unidentified=counts["unidentified"],
        conflict=counts["conflict"],
    )


def inspect_snapshot(api, account, report, phase, accounts, *, index=None, previous=None):
    """Keep account boundaries even when the SDK backlog contains other securities accounts."""
    scope = {}
    tables = {}
    label = "期初" if phase == "opening" else "期末"

    def unchanged():
        info = api.login_info().get("證券") or {}
        if info.get("account") == account and info.get("broker_id") == accounts[account]:
            return True
        report.check(
            "C09.account",
            "帳戶核對失敗",
            False,
            f"{label}查詢時登入帳號或分公司已改變，停止查詢並登出。請重新選帳。",
            "session",
        )
        return False

    def query(method):
        report.guard()
        report.event("query", method=method, window=phase)
        response = getattr(api.Account, method)()
        if response is None:
            report.check(
                ("C05." if method == "InventorySum" else "C07.") + phase + "." + method,
                method + " 查詢未取得資料",
                None,
                "SDK 未回傳資料表，請核對連線、權限及服務時段。",
                "session",
            )
            return []
        rows = records(response)
        if method != "InventorySum":
            tables[method] = rows
        selected, counts = scoped_rows(rows, method, account, accounts)
        scope[method] = counts
        report.event("query_result", method=method, window=phase, count=len(rows), scope=counts)
        return selected

    if not unchanged():
        return None
    orders = query("OrderReport")
    if not unchanged():
        return None
    fills = query("ExecReport")
    if not unchanged():
        return None
    positions = query("InventorySum")
    if not unchanged():
        return None

    names = {"OrderReport": "委託", "ExecReport": "成交", "InventorySum": "庫存"}
    details = []
    conflict = unidentified = 0
    for method, counts in scope.items():
        if counts["selected"] == counts["received"]:
            continue
        detail = f"{names[method]}共 {counts['received']} 筆，本戶 {counts['selected']} 筆"
        for field, text in (
            ("other", "排除其他帳戶"),
            ("unidentified", "缺少完整帳號或分公司"),
            ("conflict", "與登入清單不符"),
        ):
            if counts[field]:
                detail += f"，{text} {counts[field]} 筆"
        details.append(detail)
        conflict += counts["conflict"]
        unidentified += counts["unidentified"]
    if details:
        report.check(
            "C09.scope." + phase,
            label + "帳戶篩選",
            False if conflict else None if unidentified else True,
            "。".join(details) + "。只核對本戶資料。",
            "session",
        )
    valid_positions = sum(
        bool(str(p.get("Symbol", "")).strip())
        and quantity(p.get("NETQTY0"))
        and quantity(p.get("SALEQTY0"))
        for p in positions
    )
    if index is None:
        index = ReportIndex(account, accounts[account], datetime.now(TZ).strftime("%Y%m%d"))
    quality = index.ingest(tables.get("OrderReport"), tables.get("ExecReport"), previous)
    return dict(
        scope=scope,
        orders=len(orders),
        fills=len(fills),
        positions=len(positions),
        position_fields=valid_positions,
        **quality,
    )


def canonical_time(x):
    v = str(x)
    if re.fullmatch("[0-9]{9}", v):
        v = f"{v[:2]}:{v[2:4]}:{v[4:6]}.{v[6:]}"
    return clock.fromisoformat(v)


class Probe:
    """Keep only counters and local shadow results, never retain the callback object."""

    def __init__(self, symbol):
        self.symbol = symbol
        self.counts = Counter()
        self.lock = Lock()
        self.disconnected = Event()
        self.decoder = QuoteDecoder()
        self.previous = {}
        self.reference = None

    def mark(self, key):
        with self.lock:
            self.counts[key] += 1

    def callback(self, q):
        try:
            with self.lock:
                self._quote(q, datetime.now(TZ))
        except (ArithmeticError, TypeError, AttributeError, ValueError):
            self.mark("invalid")

    def _quote(self, q, now):
        if self.disconnected.is_set():
            return
        if str(q.symbol).removesuffix(".Odd") != self.symbol or q.exchange not in (
            "TWSE",
            "OTC",
            "TWSEOdd",
            "OTCOdd",
        ):
            return
        if q.simtrade != 0:
            self.counts["trial"] += 1
            return
        at = canonical_time(q.datetime)
        lag = (now - datetime.combine(now.date(), at, tzinfo=TZ)).total_seconds()
        if not -2 <= lag <= 15 or at < self.previous.get(q.exchange, clock()):
            self.counts["stale"] += 1
            return
        self.previous[q.exchange] = at
        if q.exchange.endswith("Odd") and q.data_type != 2:
            return
        if q.data_type == 1 and len(q.bid_prices) == 5 and len(q.ask_prices) == 5:
            self.counts["depth"] += 1
        if q.data_type == 3 and quantity(q.total_volume):
            self.counts["total"] += 1
        if q.data_type != 2:
            return
        decoded = self.decoder.feed(
            dict(
                symbol=self.symbol,
                exchange=q.exchange,
                data_type=2,
                datetime=at.isoformat(),
                volume=q.volume,
                close=q.close,
                simtrade=0,
            ),
            day=now.date().isoformat(),
            generation=1,
        )
        if decoded:
            if "odd_price" in decoded:
                self.counts["odd"] += 1
            else:
                self.counts["match"] += 1
                if self.reference is not None:
                    self.counts["evaluated"] += 1
                    if Decimal(decoded["price"]) >= self.reference:
                        self.counts["at_reference"] += 1


def reference_price(order, symbol, r, now=lambda: datetime.now(TZ), *, capture=None):
    """One fresh worker per run, with one first contract request after the Taipei cutoff."""
    evidence = dict(
        source="Order.contract", environment=r.manifest.get("environment"), symbol=symbol
    )

    def record(reason, price=None):
        r.reconcile["reference"] = evidence
        r.event("reference", **evidence)
        r.check(
            "C03.reference",
            "商品與當日參考價",
            True if price is not None else None,
            reason,
            "session",
        )
        return price

    started = now()
    if started.time() < clock(8):
        return record("商品檔待更新。請在台北時間 08:00 後重跑，仍可觀察行情。")
    lookup = getattr(order, "contract", None)
    if not callable(lookup):
        return record("未取得商品檔查詢介面，暫停參考價判斷。")
    # 2.1.4 shares one cache between dic and df. Never stamp an existing cache as a fetch.
    owner = getattr(lookup, "__self__", None)
    if "reference" in r.reconcile or any(
        getattr(owner, name, None) is not None for name in ("_contracts_df", "_contracts_dic")
    ):
        return record("商品檔待更新。無法確認快取的取得時間，請重新啟動一次唯讀驗收。")
    try:
        master = lookup("dic")
    except StopRun:
        raise
    except Exception:
        return record("商品檔查詢失敗，請核對資料連線。行情與帳務驗收繼續。")
    fetched = now()
    if fetched < started or fetched.date() != started.date():
        return record("商品檔取得時間異常，請核對本機時間後重跑。")
    if not isinstance(master, dict) or not master:
        return record("商品檔為空或格式異常，未更新取得時間。")
    evidence.update(fetched_at=fetched.isoformat(timespec="milliseconds"), count=len(master))
    prefix = f"台北 {fetched:%H:%M:%S} 取得商品檔。"
    item = master.get(symbol)
    if item is None or str(getattr(item, "symbol", "")) != symbol:
        return record(prefix + f"查無相符代號 {symbol}，請確認觀察代號。")
    upstream = str(getattr(item, "update_date", ""))[:10]
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", upstream):
        evidence["update_date"] = upstream
    market = str(getattr(item, "market", "")).lower()
    if market not in ("tse", "otc"):
        return record(prefix + "市場未識別或超出上市、上櫃一般漲跌幅規則的驗收範圍。")
    evidence["market"] = market
    try:
        low, price, high = [
            Decimal(str(getattr(item, field, None)))
            for field in ("bear_limit", "ref_price", "bull_limit")
        ]
        valid = all(x.is_finite() for x in (low, price, high)) and 0 < low < price < high
    except (ArithmeticError, ValueError):
        valid = False
    if not valid:
        return record(prefix + "參考價或漲跌停欄位缺漏、無效或適用特殊規則，暫停參考價判斷。")
    evidence.update(bear_limit=str(low), ref_price=str(price), bull_limit=str(high))
    if capture is not None:
        capture(item)
    return record(prefix + f"{symbol} 參考價 {price}，已核對市場和漲跌停。", price)


_QUOTE_ERRORS = {
    "SW001": "行情連線已中斷",
    "SW002": "行情登入失敗",
    "SW003": "行情訂閱失敗",
    "SW004": "行情訂閱遭拒",
    "SW005": "行情退訂失敗",
    "SW006": "行情訂閱數已達上限",
    "SW007": "行情登入嘗試已結束",
    "SW008": "行情缺少可用的驗證來源",
    "SW009": "沒有可用的行情通道",
    "SW010": "行情登入資料不完整",
    "SW011": "行情連線前檢查未通過，未進行行情登入",
}
_QUOTE_EVENTS = {
    "connected": "行情已連線",
    "login_ok": "行情登入成功",
    "contracts_ready": "行情商品檔就緒",
    "subscribe_ok": "訂閱成功",
    "unsubscribe_ok": "退訂成功",
    "login_fail": "行情登入失敗",
    "login_exhausted": "行情登入嘗試已結束",
    "login_not_attempted": "未進行行情登入",
    "subscribe_fail": "訂閱失敗",
    "disconnected": "行情連線已中斷",
}


class QuoteEvents:
    """SDK callbacks only enqueue safe fields. The worker owns the report and its sequence numbers."""

    def __init__(self):
        self.pending = deque(maxlen=32)
        self.lock = Lock()
        self.failed = Event()
        self.terminal = Event()
        self.cause = None

    def callback(self, event):
        code = str(getattr(event, "status_code", ""))
        if not re.fullmatch("SW[0-9]{3}", code):
            code = "unknown"
        kind = str(getattr(event, "event_code", "")).lower()
        if kind not in _QUOTE_EVENTS:
            kind = "unknown"
        reason = _QUOTE_ERRORS.get(code, _QUOTE_EVENTS.get(kind, "行情事件"))
        if code == "SW011":
            raw = str(getattr(event, "message", "")).lower()
            if any(
                x in raw
                for x in (
                    "too many connections",
                    "connection count exceeded the limit",
                    "連線數超過上限",
                )
            ):
                reason = "行情連線數已達上限，請確認其他 SuperPy 行情連線，釋出名額後再試"
        with self.lock:
            self.pending.append(
                dict(
                    at=datetime.now(TZ).isoformat(timespec="milliseconds"),
                    code=code,
                    kind=kind,
                    text=reason,
                )
            )
            if code in _QUOTE_ERRORS or kind in (
                "subscribe_fail",
                "login_fail",
                "login_not_attempted",
            ):
                self.failed.set()
            if code in ("SW001", "SW002", "SW007", "SW008", "SW009", "SW010", "SW011") or kind in (
                "disconnected",
                "login_fail",
                "login_exhausted",
                "login_not_attempted",
            ):
                self.terminal.set()

    def flush(self, r):
        with self.lock:
            events = list(self.pending)
            self.pending.clear()
        if events:
            log = r.reconcile.setdefault("quote_events", [])
            for entry in events:
                log.append(entry)
                r.event("quote_event", quote=entry)
                code = entry["code"]
                if code == "SW011" or (self.cause is None and code in _QUOTE_ERRORS):
                    self.cause = f"{code} · {entry['text']}"
            del log[:-32]
            r.snapshot()


class QuoteCallError(Exception):
    pass


def quote_call(quote, method, *args, **kwargs):
    # Keep SDK failures local to market data. Report writes and user stops must propagate.
    try:
        return getattr(quote, method)(*args, **kwargs)
    except StopRun:
        raise
    except Exception:
        raise QuoteCallError(method) from None


def observe_quotes(quote, probe, r, seconds):
    symbol = probe.symbol
    events = QuoteEvents()
    requested = 0
    matched = set()
    reported = None
    error = None
    r.stage("R1", "訂閱整張與零股行情")
    try:
        quote_call(quote, "set_event", events.callback)
        quote_call(quote, "set_cb", probe.callback)
        for odd in (False, True):
            r.guard()
            if events.terminal.is_set() or probe.disconnected.is_set():
                break
            requested += 1
            quote_call(quote, "subscribe", symbol, odd=odd)
            events.flush(r)
        subscriptions = quote_call(quote, "get_subscriptions")
        if isinstance(subscriptions, (dict, list, tuple, set)):
            reported = len(subscriptions)
            for exchange in ("TWSE", "OTC"):
                if f"{exchange}.{symbol}" in subscriptions:
                    matched.add("整張")
                if f"{exchange}Odd.{symbol}.Odd" in subscriptions:
                    matched.add("零股")
        if not matched:
            # The SDK delivers errors on another thread after the synchronous subscribe call.
            events.failed.wait(0.5)
        events.flush(r)
        r.reconcile["subscription"] = dict(
            requested=requested, reported=reported, matched=sorted(matched)
        )
        r.event("subscription", **r.reconcile["subscription"])
        end = time.monotonic() + seconds
        while matched and not events.terminal.is_set() and time.monotonic() < end:
            r.guard()
            if probe.disconnected.is_set():
                break
            events.flush(r)
            with probe.lock:
                counts = probe.counts.copy()
            r.event("sample", counters=dict(counts))
            r.message = f"已訂閱{'、'.join(sorted(matched))} · 觀察剩 {int(end - time.monotonic()) + 1} 秒 · 成交 {counts['match']} · 五檔 {counts['depth']}"
            r.snapshot()
            events.terminal.wait(min(1, max(0, end - time.monotonic())))
    except StopRun:
        raise
    except QuoteCallError as exc:
        error = f"SWQuote.{exc} 呼叫失敗，請核對行情連線"
    finally:
        # A disconnect emitted by our own unsubscribe must not become a stream failure.
        interrupted = events.terminal.is_set()
        try:
            events.flush(r)
        finally:
            if requested:
                try:
                    quote_call(quote, "unsubscribe_all")
                except QuoteCallError:
                    r.check(
                        "C02.unsubscribe",
                        "行情退訂",
                        False,
                        "退訂呼叫失敗，請核對會話是否已結束。",
                        "session",
                    )
    detail = events.cause or error
    if interrupted or error or not matched:
        state = False if detail or interrupted else None
        detail = detail or "未回讀到本次商品的有效行情訂閱，請核對商品與行情連線"
        detail += "。已停止等待行情，繼續核對帳務。"
    elif len(matched) == 1:
        state = False if detail else None
        detail = f"僅回讀到{next(iter(matched))}訂閱。" + (detail or "請核對另一種訂閱。")
    else:
        state = True
        detail = "已回讀本次商品整張及零股訂閱。"
    r.check("C02.subscription", "行情訂閱", state, detail, "session")


def available_accounts(api):
    reply = api.show_account()
    rows = records(reply) if reply is not None else []
    available = {}
    for row in rows:
        number = row.get("account")
        if (
            row.get("account_flag") in ("證券", "S")
            and identifier(number) and identifier(row.get("broker_id"))
        ):
            # The SDK indexes by account alone. Never silently select an ambiguous entry.
            if sum(other.get("account") == number for other in rows) == 1:
                available[number] = row.get("broker_id")
    return available


def observe(api, r, account, symbol, seconds=60):
    """Require an unambiguous SDK account and verify the selected scope before querying."""
    r.stage("R1", "SDK 登入成功，正在取得可用證券帳戶")
    available = available_accounts(api)
    if not available:
        r.check(
            "C04.account",
            "選擇帳戶",
            False,
            "沒有可唯一識別的證券帳戶，請核對站別及帳戶權限。",
            "session",
        )
        return
    if account is None:
        r.stage("R1", f"SDK 登入成功 · 請在本機視窗從 {len(available)} 個證券帳戶中選擇並確認")
        account = select_account(r, available)
    elif not account and len(available) == 1:
        account = next(iter(available))
    if account not in available or not identifier(available[account]):
        r.check(
            "C04.account", "選擇帳戶", False, "無法核對所選帳號與分公司，已停止查詢。", "session"
        )
        return
    r.guard()
    r.stage("R1", "正在設定證券帳戶及核對 SDK 回讀")
    api.set_Account(account)
    info = api.login_info().get("證券", {})
    if info.get("account") != account or (
        available[account] and info.get("broker_id") != available[account]
    ):
        r.check("C04.account", "選擇帳戶", False, "回讀不一致，停止查詢。", "session")
        return
    r.check(
        "C01.session", "登入與選帳回讀", True, "已核對同一會話的證券帳戶，不含交易權限。", "session"
    )
    probe = Probe(symbol)
    api.set_disconnect_cb(lambda *_: probe.disconnected.set())

    day = datetime.now(TZ).strftime("%Y%m%d")
    opening_index = ReportIndex(account, available[account], day)
    closing_index = ReportIndex(account, available[account], day)
    callbacks = EventBuffer()
    api.Order.set_event(callbacks.receive)
    r.guard()
    r.stage("R1", "讀取期初委託、成交及庫存")
    opening = inspect_snapshot(api, account, r, "opening", available, index=opening_index)
    if opening is None:
        return
    r.reconcile["opening"] = opening
    r.event("snapshot", window="opening", **r.reconcile["opening"])
    if probe.disconnected.is_set():
        r.check("D01.connection", "連線中斷", False, "初始查詢期間失聯，請重新登入。", "session")
        return
    r.stage("R1", "核對商品主檔")
    quote = getattr(api, "SWQuote", None)
    probe.reference = reference_price(api.Order, symbol, r)
    r.check(
        "C04.access",
        "帳戶服務",
        True if quote is not None else None,
        "已取得行情介面。交易資格未知。" if quote is not None else "帳戶未提供行情介面。",
        "session",
    )
    if quote is not None:
        observe_quotes(quote, probe, r, seconds)
    if probe.disconnected.is_set():
        r.check(
            "D01.connection", "連線中斷", False, "停止使用舊會話，請重新登入後核對。", "session"
        )
        return
    r.guard()
    r.stage("R1", "核對期末帳務及回報")
    final = inspect_snapshot(
        api, account, r, "closing", available, index=closing_index, previous=opening_index
    )
    if final is None:
        return
    r.event("snapshot", window="closing", **final)
    if probe.disconnected.is_set():
        raise RuntimeError("connection lost")
    if datetime.now(TZ).strftime("%Y%m%d") != day:
        r.check(
            "D02.scope", "查詢關聯", None, "觀察跨越台北日期，請在同一交易日重新核對。", "session"
        )
        return
    events = callbacks.finish(closing_index)
    r.reconcile["callbacks"] = events
    r.event("order_callbacks", **events)
    r.reconcile["closing"] = final
    with probe.lock:
        counts = probe.counts.copy()
    counts["order_event"] = events["matched"]
    counts["unscoped_event"] = events["received"] - events["matched"]
    r.reconcile["counters"] = dict(counts)
    r.check(
        "C09.account",
        "期初期末帳戶與分公司一致",
        True,
        "帳戶選取於兩次查詢前後均一致。未驗切帳後的交易權限。",
        "session",
    )
    r.check(
        "D06.stream",
        "整張及零股到價",
        True if counts["match"] and counts["odd"] else None,
        f"整張 {counts['match']} 筆，零股 {counts['odd']} 筆。排除試撮 {counts['trial']}、過期 {counts['stale']}、格式錯誤 {counts['invalid']}。",
        "session",
    )
    for key, title in [
        ("match", "整張成交"),
        ("total", "累計量"),
        ("depth", "五檔"),
        ("odd", "零股成交"),
        ("evaluated", "參考價影子判斷"),
    ]:
        r.check(
            "C02." + key,
            title,
            True if counts[key] else None,
            (
                "商品檔待核對，未執行參考價判斷。"
                if key == "evaluated" and probe.reference is None
                else "本次沒有可用的行情訂閱，請先檢查行情訂閱結果。"
                if not counts[key] and not r.reconcile.get("subscription", {}).get("matched")
                else f"有效 {counts[key]} 筆。空白時請核對時段、資料權限與成交量。"
            ),
            "session",
        )
    r.check(
        "C05.inventory",
        "庫存欄位",
        final["position_fields"] == final["positions"] if final["positions"] else None,
        f"庫存 {final['positions']} 列，總量與可賣量欄位可讀 {final['position_fields']} 列。未驗帳戶額度。",
        "session",
    )
    report_checks(r, final, events)


def report_checks(r, snapshot, events):
    """Attribute observations separately from the completeness of a reconciliation."""
    invalid = snapshot["order_invalid"]
    bad_fill = snapshot["fill_invalid"]
    accepted = snapshot["order_keys"]
    distinct = snapshot["unique_fills"]
    conflicts = snapshot["conflicts"]
    linked = snapshot["matched"]
    empty = "本戶沒有可核對的回報，無須為驗收下單。"
    r.check(
        "C07.orders",
        "委託查詢",
        True if accepted and not invalid else None,
        (
            f"本戶 {snapshot['orders']} 列，當日可核對受理 {accepted} 筆，錯誤回報 {snapshot['rejected']} 列，"
            f"欄位或日期待核對 {invalid} 列。"
        )
        if snapshot["orders"]
        else empty,
        "session",
    )
    r.check(
        "C07.fills",
        "成交查詢",
        True if distinct and not (bad_fill or conflicts) else None,
        (
            f"本戶 {snapshot['fills']} 列，當日不同成交序號 {distinct} 筆，重複 {snapshot['duplicates']} 列，"
            f"欄位或日期待核對 {bad_fill} 列。"
        )
        if snapshot["fills"]
        else empty,
        "session",
    )
    r.check(
        "C07.events",
        "交易回調",
        False
        if events["conflict"]
        else True
        if events["matched"] and not (events["dropped"] or events["ambiguous"])
        else None,
        f"接收 {events['received']} 個回調，本戶可核對 {events['matched']} 個，其他帳戶 {events['other']} 個，"
        f"待確認 {events['pending']} 個，歸屬不唯一 {events['ambiguous']} 個，衝突 {events['conflict']} 個，"
        f"未完整收錄 {events['dropped']} 個。回調不計成交，未主動送單。",
        "session",
    )
    consistent = linked and linked == distinct and not (
        bad_fill or invalid or snapshot["lost"] or snapshot["lost_orders"]
    )
    r.check(
        "D02.scope",
        "查詢關聯",
        False if conflicts else True if consistent else None,
        f"唯一關聯 {linked} 筆，跨次重見 {snapshot['replayed']} 筆，期末缺少 "
        f"{snapshot['lost_orders']} 筆委託、{snapshot['lost']} 筆成交，"
        f"內容或數量衝突 {conflicts} 組。只核對本戶查詢，不更新策略帳本。",
        "session",
    )


def manual_session(r, sdk):
    r.stage("R1", "請在本機登入視窗選擇站別並啟動唯讀驗收")
    user, pwd, symbol, simulation = login_form(r)
    r.guard()
    r.manifest["environment"] = "test-readonly" if simulation else "production-readonly"
    r.stage("R1", "正在登入，帳密不寫入驗收報告")
    api = sdk.login(person_id=user, person_pwd=pwd, simulation=simulation)
    del user, pwd
    if not callable(getattr(api, "show_account", None)):
        r.check("C01.session", "登入未完成", False, "請確認站別、憑證、連線及帳戶狀態。", "session")
        return
    try:
        r.guard()
        r.check(
            "C01.login", "SDK 登入成功", True, "SDK 已提供帳戶清單介面，仍須選帳回讀。", "session"
        )
        observe(api, r, None, symbol)
    finally:
        api.logout()
        r.event("logout", result="returned")
