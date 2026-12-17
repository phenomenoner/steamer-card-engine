"""Credential-free tests for Steamer's local acceptance center."""

import json
from datetime import datetime
from types import SimpleNamespace as NS
from zipfile import ZipFile
from io import BytesIO

from steamer_card_engine import acceptance_cases as cases, acceptance_session as session
from steamer_card_engine.acceptance_report import Report, support, TZ, read, StopRun
from steamer_card_engine.acceptance_center import AcceptanceCenter
from steamer_card_engine.acceptance_worker import run
from test_workshop_v3_api import app_for, client_for, operator, invoke

import pytest
from steamer_card_engine import superpy_contract as rules, superpy_sim as sim
from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_v3_ledger import create_ledger


def test_strategy_tag_is_stable_unique_and_survives_restart(monkeypatch):
    book = create_ledger("independent", ["one"], "500000")
    sim.attach(book, "2026-12-09", ["DEMO-A"])
    order = dict(
        id="paper-" + "a" * 24,
        instance="one",
        side="buy",
        lots=1,
        price="100",
        symbol="DEMO-A",
        at="09:10",
    )
    sim.submit(book, order)
    copy = json.loads(json.dumps(book))
    tag = copy["superpy"]["orders"][order["id"]]["request"]["name"]
    assert (
        tag == rules.order_name(order["id"]) and len(tag) == 16 and tag.isalnum() and tag.isascii()
    )
    sim.submit(copy, order)
    assert copy == book
    other = {**order, "id": order["id"] + "-more"}
    assert tag != rules.order_name(other["id"])
    monkeypatch.setattr(rules, "order_name", lambda oid: tag)
    with pytest.raises(ProgramError, match="碰撞"):
        sim.submit(copy, other)
    assert copy == book


@pytest.mark.parametrize("bad", ["", "a" * 17, "x y", "中文", "paper-test", None, "ABC\n"])
def test_bad_strategy_tag_refused(bad):
    with pytest.raises(ProgramError):
        rules.check_name(bad)


class FakeSDK:
    """No real SDK, credentials or network. Trading methods must never be reached."""

    def __init__(self, empty=False):
        self.called = []
        self.scope = dict(
            Account="private-account",
            BrokerId="office",
            TradeDate=datetime.now(TZ).strftime("%Y%m%d"),
            OrderNo="n1",
            Market="0",
            OrderFunc="I",
            AfterQty="1",
            ErrCode="0",
            CNT="000011",
            Price=100,
            StockID="2330",
            Side="B",
            OrdLot="0",
            OrdClass="0",
        )
        self.rows = [] if empty else [self.scope]
        self.ref = NS(
            symbol="2330",
            market="tse",
            ref_price=100,
            bull_limit=110,
            bear_limit=90,
            update_date=datetime.now(TZ).date(),
        )
        self.Order = NS(set_event=self.set_event, contract=lambda form: {"2330": self.ref})
        self.Account = NS(
            OrderReport=lambda: self.rows,
            ExecReport=lambda: [
                dict(p, OrderFunc="F", MarketNoN="000012", DealQtyN=1, PriceN=100)
                for p in self.rows
            ],
            InventorySum=lambda: (
                [
                    dict(
                        Symbol="2330",
                        Account="private-account",
                        BrokerID="office",
                        NETQTY0=1000,
                        SALEQTY0=1000,
                    )
                ]
                if self.rows
                else []
            ),
        )
        self.SWQuote = NS(
            set_cb=self.set_cb,
            set_event=lambda callback: setattr(self, "quote_event", callback),
            subscribe=self.subscribe,
            get_subscriptions=lambda: ["TWSE.2330", "TWSEOdd.2330.Odd"],
            unsubscribe_all=lambda: self.called.append("unsubscribe"),
        )

    def show_account(self):
        return [dict(account_flag="證券", account="private-account", broker_id="office")]

    def set_Account(self, x):
        self.chosen = x

    def login_info(self):
        return {"證券": {"account": self.chosen, "broker_id": "office"}}

    def set_disconnect_cb(self, fn):
        self.disconnect = fn

    def set_event(self, fn):
        self.event = fn

    def set_cb(self, fn):
        self.cb = fn

    def subscribe(self, symbol, odd=False):
        self.called.append("odd" if odd else "board")
        for kind in [1, 2, 3]:
            self.cb(
                NS(
                    exchange="TWSEOdd" if odd else "TWSE",
                    symbol=symbol,
                    simtrade=0,
                    data_type=kind,
                    datetime=datetime.now(TZ).strftime("%H%M%S%f")[:9],
                    bid_prices=[1] * 5,
                    ask_prices=[1] * 5,
                    volume=1,
                    total_volume=99,
                    close=101,
                )
            )
        if self.rows:
            self.event(NS(detail="sensitive callback"))

    def logout(self):
        self.called.append("logout")


@pytest.mark.parametrize("empty", [True, False])
def test_operator_login_to_readback_and_sanitized_report(tmp_path, monkeypatch, empty):
    mock = FakeSDK(empty)
    r = Report(tmp_path, "readonly")
    monkeypatch.setattr(
        session, "login_form", lambda r: ["private-id", "secret-password", "2330", True]
    )
    monkeypatch.setattr(session, "prompt", lambda r, labels: 0)
    reference = session.reference_price
    monkeypatch.setattr(
        session,
        "reference_price",
        lambda *args: reference(*args, now=lambda: datetime(2026, 12, 15, 9, tzinfo=TZ)),
    )
    original = session.observe
    monkeypatch.setattr(session, "observe", lambda *args: original(*args, seconds=0))

    def connect(**kw):
        assert kw["simulation"] and kw["person_pwd"] == "secret-password"
        return mock

    session.manual_session(r, NS(login=connect))
    r.finish()
    assert mock.called == ["board", "odd", "unsubscribe", "logout"]
    assert r.reconcile["counters"]["evaluated"] == 1
    assert r.reconcile["closing"]["matched"] == int(not empty)
    status = {c["id"]: c["status"] for c in r.rows}
    assert status["C07.orders"] == ("missing" if empty else "pass")
    assert status["C02.odd"] == "pass" and status["C02.total"] == "pass"
    (tmp_path / "native-trace.log").write_text("secret-password", encoding="utf8")
    z = ZipFile(BytesIO(support(tmp_path)))
    alltext = "".join(z.read(n).decode("utf8") for n in z.namelist())
    assert all(
        s not in alltext
        for s in ["private-id", "private-account", "secret-password", "sensitive callback"]
    )
    (tmp_path / "checks.json").write_text("[]", encoding="utf8")
    with pytest.raises(ValueError):
        support(tmp_path)


def test_wrong_scope_disconnect_and_login_stop(tmp_path, monkeypatch):
    mock = FakeSDK()
    r = Report(tmp_path, "readonly")
    session.observe(mock, r, "wrong", "2330", 0)
    assert r.rows[-1]["status"] == "fail" and not mock.called
    mock.scope["Account"] = "foreign"
    session.observe(mock, r, "", "2330", 0)
    assert r.reconcile["opening"]["orders"] == 0
    assert r.reconcile["closing"]["matched"] == 0
    assert any(c["id"] == "C09.scope.opening" and c["status"] == "fail" for c in r.rows)
    mock.scope["Account"] = "private-account"
    mock.SWQuote.subscribe = lambda *a, **kw: mock.disconnect()
    session.observe(mock, r, "", "2330", 0)
    assert r.rows[-1]["id"] == "D01.connection" and r.rows[-1]["status"] == "fail"
    (tmp_path / "stop").touch()
    monkeypatch.setattr(session, "login_form", lambda r: ["id", "pwd", "2330", True])
    with pytest.raises(StopRun):
        session.manual_session(r, NS())


def test_quote_clock_stale_trial_and_reset():
    probe = session.Probe("2330")
    now = datetime(2026, 12, 9, 10, tzinfo=TZ)
    row = NS(
        symbol="2330",
        exchange="TWSE",
        datetime="095940000",
        simtrade=0,
        data_type=2,
        volume=1,
        close=100,
    )
    probe._quote(row, now)
    row.simtrade = 1
    probe._quote(row, now)
    row.simtrade = 0
    row.datetime = "10:00:00.012"
    probe._quote(row, now)
    probe.disconnected.set()
    probe._quote(row, now)
    assert probe.counts == {"stale": 1, "trial": 1, "match": 1}


def test_no_live_fallback_and_no_secret_on_failure(tmp_path, monkeypatch):
    def fail(*args):
        raise RuntimeError("private message with credentials")

    monkeypatch.setattr(cases, "contract_check", fail)
    run(tmp_path, "readonly")
    assert read(tmp_path, "result.json")["status"] == "fail"
    assert "private message" not in (tmp_path / "events.jsonl").read_text(encoding="utf8")
    with pytest.raises(ValueError):
        run(tmp_path, "trade")


def test_operator_only_no_login_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("STEAMER_ACCEPTANCE_LOGIN", raising=False)
    with client_for(app_for(tmp_path)) as c:
        op = operator(c)
        author = {
            "Authorization": "Bearer " + (tmp_path / "v3" / "author.token").read_text().strip()
        }
        invoke(c, "POST", "/acceptance", 403, headers=author, json={"mode": "offline"})
        assert not invoke(c, "GET", "/acceptance", headers=op)["readonly"]
        for data in [{"mode": "readonly"}, {"mode": "automatic"}]:
            invoke(c, "POST", "/acceptance", 422, headers=op, json=data)
        invalid = invoke(
            c, "POST", "/acceptance", 404, headers=op, json={"mode": "offline", "password": "test"}
        )
        assert invalid["diagnostic"]["code"] == "UNKNOWN_FIELD"
        invoke(c, "GET", "/acceptance/invalid/support", 422, headers=op)
        assert not (tmp_path / "v3" / "acceptance").exists()


def test_interruption_is_not_success(tmp_path):
    center = AcceptanceCenter(tmp_path)
    folder = tmp_path / ("a" * 32)
    folder.mkdir()
    Report(folder, "offline")
    row = center.overview()["result"]
    assert row["status"] == "interrupted" and not row["exportable"]
    with pytest.raises(ValueError):
        center.export(folder.name)
    with pytest.raises(ValueError):
        center.folder("../")


def test_no_inventory_reply_still_collects_quotes(tmp_path):
    mock = FakeSDK()
    mock.Account.InventorySum = lambda: None
    mock.Order.contract = lambda *_: None
    r = Report(tmp_path, "readonly")
    session.observe(mock, r, "", "2330", 0)
    states = {c["id"]: c["status"] for c in r.rows}
    assert states["C05.inventory"] == states["C03.reference"] == "missing"
    assert states["C02.match"] == "pass" and states["C02.evaluated"] == "missing"


def test_case_matrix_and_missing_sdk_never_prompt(tmp_path, monkeypatch):
    def missing(*unused):
        raise cases.metadata.PackageNotFoundError()

    monkeypatch.setattr(cases.metadata, "version", missing)
    monkeypatch.setattr(session, "login_form", lambda _: pytest.fail("missing SDK attempted login"))
    run(tmp_path, "readonly")
    row = read(tmp_path, "result.json")
    assert row["status"] == "missing" and row["trade_enabled"] is False
    assert {c["id"][:3] for c in row["checks"]} == {
        f"{prefix}{n:02}" for prefix in "CD" for n in range(1, 10)
    }
    assert [c["id"] for c in row["checks"] if c["status"] != "pass"] == ["C08.sdk", "C01.session"]
    assert all(
        e["identical"]
        for e in (
            json.loads(line)
            for line in (tmp_path / "events.jsonl").read_text(encoding="utf8").splitlines()
        )
        if e["event"] == "resume"
    )


def test_real_operator_route_owns_process_and_protects_evidence(tmp_path, monkeypatch):
    import time
    import base64

    monkeypatch.delenv("STEAMER_ACCEPTANCE_LOGIN", raising=False)
    app = app_for(tmp_path)
    with client_for(app) as c:
        op = operator(c)
        started = invoke(c, "POST", "/acceptance", headers=op, json={"mode": "offline"})
        key = started["active"]
        assert key == started["result"]["id"]
        invoke(c, "POST", "/acceptance", 409, headers=op, json={"mode": "offline"})
        invoke(c, "POST", "/acceptance/wrong/stop", 422, headers=op, json={})
        for _ in range(180):
            latest = invoke(c, "GET", "/acceptance", headers=op)
            if not latest["active"]:
                break
            time.sleep(0.5)
        result = latest["result"]
        assert not latest["active"] and result["status"] in ("pass", "missing"), result
        assert not [x for x in result["checks"] if x["status"] != "pass" and x["id"] != "C08.sdk"]
        pack = invoke(c, "GET", f"/acceptance/{key}/support", headers=op)
        z = ZipFile(BytesIO(base64.b64decode(pack["content"])))
        assert "summary.html" in z.namelist() and len(z.namelist()) == 7
    with client_for(app_for(tmp_path)) as c:
        op = operator(c)
        assert invoke(c, "GET", "/acceptance", headers=op)["result"] == result
        (tmp_path / "v3" / "acceptance" / key / "summary.html").write_text(
            "changed", encoding="utf8"
        )
        assert invoke(c, "GET", "/acceptance", headers=op)["result"]["status"] == "interrupted"
        invoke(c, "GET", f"/acceptance/{key}/support", 422, headers=op)


def test_account_choice_and_scope(tmp_path, monkeypatch):
    r = Report(tmp_path, "readonly")
    api = FakeSDK()
    api.show_account = lambda: [
        dict(account_flag="期貨", account="future"),
        dict(account_flag="S", account="other", broker_id="1234"),
        dict(account_flag="證券", account="private-account", broker_id="5678"),
    ]
    api.scope["BrokerId"] = "5678"
    api.login_info = lambda: {"證券": {"account": api.chosen, "broker_id": "5678"}}

    def pick(report, options):
        assert "登入成功" in report.message and len(options) == 2
        assert "other" in options[0] and "5678" in options[1] and "private-account" in options[1]
        return 1

    monkeypatch.setattr(session, "prompt", pick)
    session.observe(api, r, None, "2330", 0)
    assert api.chosen == "private-account" and api.called == ["board", "odd", "unsubscribe"]
    api.login_info = lambda: {"證券": {"account": api.chosen, "broker_id": "1234"}}
    session.observe(api, r, None, "2330", 0)
    assert r.rows[-1]["id"] == "C04.account" and r.rows[-1]["status"] == "fail"
    assert "private-account" not in (tmp_path / "events.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("scenario", ["cancel", "empty", "ambiguous", "denied"])
def test_no_query_without_choice(tmp_path, monkeypatch, scenario):
    api = FakeSDK()
    r = Report(tmp_path, "readonly")
    monkeypatch.setattr(session, "login_form", lambda r: ["private-id", "secret", "2330", False])
    sdk = NS(login=lambda **kw: api if scenario != "denied" else None)
    if scenario == "cancel":

        def cancel(*args):
            raise StopRun()

        monkeypatch.setattr(session, "prompt", cancel)
        with pytest.raises(StopRun):
            session.manual_session(r, sdk)
    else:
        api.show_account = lambda: (
            [] if scenario == "empty" else [dict(account_flag="S", account="a")] * 2
        )
        session.manual_session(r, sdk)
        assert r.rows[-1]["status"] == "fail"
    assert not hasattr(api, "chosen")
    assert api.called == ([] if scenario == "denied" else ["logout"])


def test_console_and_exit(tmp_path):
    import subprocess
    import sys
    import threading

    center = AcceptanceCenter(tmp_path)
    folder = tmp_path / ("b" * 32)
    folder.mkdir()
    Report(folder, "readonly").stage("R1", "正在登入")
    program = """
import sys
print('[系統訊息] 路徑設定完成（環境=正式下單環境）。')
print('-------------- OnLogonResponse() --------------')
print('--- IsSucceed:False ReplyString:secret token')
print("[{'account': 'private-account'}]")
print('[系統訊息] 登入過程中連線中斷。secret')
print('[系統訊息]登入失敗，憑證錯誤代碼：123', file=sys.stderr)
sys.exit(17)
"""
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-u", "-c", program],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    center.process, center.active = proc, folder.name
    lines = center.consoles[folder.name] = []
    reader = threading.Thread(target=center._drain, args=(proc.stdout, lines))
    reader.start()
    center._watch(proc, folder, reader)
    result = center.overview()["result"]
    assert result["status"] == "interrupted" and not result["exportable"]
    assert "0x00000011" in result["message"] and "正在登入" in result["message"]
    assert [line["text"] for line in result["console"]] == [
        "[系統訊息] 路徑設定完成（環境=正式下單環境）。",
        "-------------- OnLogonResponse() --------------",
        "--- IsSucceed:False ReplyString:[已遮蔽]",
        "[系統訊息]登入失敗，憑證錯誤代碼：123",
    ]
    assert "console" not in AcceptanceCenter(tmp_path).overview()["result"]
    assert "secret" not in str(result) and "private-account" not in str(result)


def test_result_replacement_has_bounded_retry(tmp_path, monkeypatch):
    from pathlib import Path
    from steamer_card_engine.acceptance_report import save

    original = Path.replace
    attempts = []

    def busy(self, path):
        attempts.append(path)
        if len(attempts) != 3:
            raise PermissionError("busy")
        return original(self, path)

    monkeypatch.setattr(Path, "replace", busy)
    save(tmp_path, "result.json", {"value": 1})
    assert len(attempts) == 3
    with pytest.raises(PermissionError):
        save(tmp_path, "result.json", {"value": 2})
    assert len(attempts) == 8 and read(tmp_path, "result.json") == {"value": 1}


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows native operator prompts")
def test_native_prompt_isolation_and_readonly_choice(tmp_path, monkeypatch):
    """Exercise the real Tk widgets and private pipe in a disposable interpreter without loading the SDK."""
    import subprocess
    from pathlib import Path

    bootstrap = r"""
import runpy, sys, tkinter as tk
from tkinter import ttk

def drive(root):
    root.withdraw()
    children = root.winfo_children()[0].winfo_children()
    combo, = [w for w in children if isinstance(w, ttk.Combobox)]
    assert str(combo.cget("state")) == "readonly"
    entries = [w for w in children if type(w) is ttk.Entry]
    submit = [w for w in children if isinstance(w, ttk.Button)][-1]
    if entries:
        assert len(entries) == 3 and combo.current() == 0
        entries[0].insert(0, "synthetic-id")
        entries[1].insert(0, "synthetic-secret")
    else:
        assert combo.current() == -1
        submit.invoke()
        assert root.winfo_exists()
        combo.current(1)
    submit.invoke()

tk.Tk.mainloop = drive
runpy.run_path(sys.argv[1], run_name="__main__")
"""
    original = subprocess.run

    def isolated(args, **kwargs):
        assert Path(args[-1]).name == "acceptance_prompt.py"
        assert "synthetic" not in str(args)
        return original([*args[:-1], "-c", bootstrap, args[-1]], **kwargs)

    monkeypatch.setattr(subprocess, "run", isolated)
    r = Report(tmp_path, "readonly")
    assert session.login_form(r) == ["synthetic-id", "synthetic-secret", "2330", True]
    assert session.select_account(r, {"synthetic-1": "A", "synthetic-2": "B"}) == "synthetic-2"
    assert all(b"synthetic-secret" not in f.read_bytes() for f in tmp_path.iterdir() if f.is_file())


def test_taipei_contract_clock_and_upstream_date(tmp_path):
    from decimal import Decimal

    api = FakeSDK()
    api.ref.update_date = "2026-12-14 00:00:00"
    r = Report(tmp_path, "readonly")
    calls = []

    def fetch(form):
        calls.append(form)
        return {"2330": api.ref}

    api.Order.contract = fetch
    assert session.reference_price(
        api.Order, "2330", r, lambda: datetime(2026, 12, 15, 8, tzinfo=TZ)
    ) == Decimal(100)
    ref = r.reconcile["reference"]
    assert ref["fetched_at"] == "2026-12-15T08:00:00.000+08:00"
    assert ref["update_date"] == "2026-12-14" and ref["market"] == "tse"
    assert calls == ["dic"] and r.rows[-1]["status"] == "pass"


@pytest.mark.parametrize(
    "case", ["early", "cached", "wrong_market", "missing", "zero", "nan", "equal", "empty", "error"]
)
def test_reference_never_uses_unqualified_data(tmp_path, case):
    r = Report(tmp_path, "readonly")
    item = FakeSDK().ref
    calls = []

    class Contract:
        _contracts_df = 1 if case == "cached" else None

        def contract(self, form):
            calls.append(form)
            if case == "error":
                raise ValueError("private upstream")
            if case == "wrong_market":
                item.market = "oes"
            if case in ("zero", "nan", "equal"):
                item.bear_limit = dict(zero=0, nan=float("nan"), equal=100)[case]
            return {} if case == "empty" else {"2330": item}

    at = (
        datetime(2026, 12, 15, 7, 59, tzinfo=TZ)
        if case == "early"
        else datetime(2026, 12, 15, 9, tzinfo=TZ)
    )
    assert (
        session.reference_price(Contract(), "0050" if case == "missing" else "2330", r, lambda: at)
        is None
    )
    assert r.rows[-1]["status"] == "missing"
    if case in ("early", "cached"):
        assert not calls
    if case in ("early", "cached", "error", "empty"):
        assert "fetched_at" not in r.reconcile["reference"]
    assert "private upstream" not in str(r.rows)


@pytest.mark.parametrize(
    "reason,limited", [("Connection count exceeded the limit.", True), ("other reason", False)]
)
def test_sw011_stops_wait_keeps_closing_and_redacts(tmp_path, monkeypatch, reason, limited):
    r = Report(tmp_path, "readonly")
    api = FakeSDK()

    def deny(symbol, odd):
        api.called.append("attempt")
        api.quote_event(
            NS(
                event_code="login_not_attempted",
                status_code="SW011",
                message=reason + " private-value",
            )
        )
        api.quote_event(
            NS(event_code="subscribe_fail", status_code="SW003", message="private-value")
        )

    api.SWQuote.subscribe = deny
    api.SWQuote.get_subscriptions = lambda: []
    monkeypatch.setattr(session, "login_form", lambda _: ["private-id", "secret", "2330", False])
    monkeypatch.setattr(session, "select_account", lambda *_: "private-account")
    original = r.event

    def record(kind, **data):
        assert kind != "sample"
        original(kind, **data)

    monkeypatch.setattr(r, "event", record)
    session.manual_session(r, NS(login=lambda **kw: api))
    r.finish()
    assert api.called == ["attempt", "unsubscribe", "logout"]
    assert r.reconcile["closing"]["positions"] == 1
    result = read(tmp_path, "result.json")
    assert [e["code"] for e in result["quote_events"]] == ["SW011", "SW003"]
    failure = next(c for c in r.rows if c["id"] == "C02.subscription")
    assert failure["status"] == "fail" and "SW011" in failure["detail"]
    assert ("連線數已達上限" in failure["detail"]) == limited
    assert all(b"private-value" not in p.read_bytes() for p in tmp_path.iterdir() if p.is_file())


@pytest.mark.parametrize("keys", [[], ["TWSE.0050"], ["TWSE.2330"]])
def test_subscription_exact_keys_partial_or_missing(tmp_path, keys):
    r = Report(tmp_path, "readonly")
    api = FakeSDK()
    api.SWQuote.get_subscriptions = lambda: keys

    def subscribe(symbol, odd):
        if not odd and keys == ["TWSE.2330"]:
            api.subscribe(symbol)
        else:
            api.quote_event(NS(event_code="subscribe_fail", status_code="SW003", message="private"))

    api.SWQuote.subscribe = subscribe
    session.observe(api, r, "", "2330", 0)
    assert r.reconcile["subscription"]["matched"] == (["整張"] if keys == ["TWSE.2330"] else [])
    assert bool(r.reconcile["counters"].get("match")) == (keys == ["TWSE.2330"])
    assert "closing" in r.reconcile and api.called[-1] == "unsubscribe"
    assert next(c for c in r.rows if c["id"] == "C02.subscription")["status"] == "fail"


@pytest.mark.parametrize("method", ["set_event", "subscribe", "unsubscribe_all"])
def test_sdk_quote_exception_still_reconciles_account(tmp_path, method):
    api = FakeSDK()

    def fail(*args, **kwargs):
        raise RuntimeError("private SDK failure")

    setattr(api.SWQuote, method, fail)
    r = Report(tmp_path, "readonly")
    session.observe(api, r, "", "2330", 0)
    assert r.reconcile["closing"]["positions"] == 1
    assert any(c["status"] == "fail" and c["id"].startswith("C02.") for c in r.rows)
    assert "private SDK" not in str(r.rows)
    assert ("unsubscribe" in api.called) == (method == "subscribe")


def test_two_orders_from_another_available_account_do_not_abort_readonly(tmp_path, monkeypatch):
    api = FakeSDK()
    api.show_account = lambda: [
        dict(account_flag="證券", account="private-account", broker_id="office"),
        dict(account_flag="證券", account="other-private", broker_id="other-branch"),
    ]
    api.rows = [dict(api.scope, Account="other-private", BrokerId="other-branch") for _ in range(2)]
    api.Account.ExecReport = lambda: []
    monkeypatch.setattr(session, "login_form", lambda _: ["fake", "secret", "2330", False])
    monkeypatch.setattr(session, "select_account", lambda *_: "private-account")
    observe = session.observe
    monkeypatch.setattr(session, "observe", lambda *args: observe(*args, seconds=0))
    r = Report(tmp_path, "readonly")
    session.manual_session(r, NS(login=lambda **kwargs: api))
    r.finish()
    assert api.called == ["board", "odd", "unsubscribe", "logout"]
    assert r.reconcile["counters"]["unscoped_event"] == 2
    for phase in ["opening", "closing"]:
        snapshot = r.reconcile[phase]
        assert snapshot["scope"]["OrderReport"] == dict(
            received=2, selected=0, other=2, conflict=0, unidentified=0
        )
        assert snapshot["positions"] == 1 and snapshot["orders"] == snapshot["matched"] == 0
    checks = {c["id"]: c for c in r.rows}
    assert "排除其他帳戶 2 筆" in checks["C09.scope.opening"]["detail"]
    assert checks["C07.orders"]["status"] == checks["C07.events"]["status"] == "missing"
    assert checks["C05.inventory"]["status"] == checks["C09.account"]["status"] == "pass"
    assert not any(c["status"] == "fail" for c in r.rows)
    with ZipFile(BytesIO(support(tmp_path))) as z:
        content = b"".join(z.read(n) for n in z.namelist())
    assert all(
        value not in content
        for value in (b"private-account", b"other-private", b"other-branch", b"sensitive callback")
    )


def test_mixed_rows_cannot_cross_match_orders_fills_or_inventory(tmp_path):
    api = FakeSDK()
    api.chosen = "0000123"
    accounts = {"0000123": "office", "0000124": "office"}
    own = dict(api.scope, Account=api.chosen)
    other = dict(own, Account="0000124", OrderNo="foreign-key")
    api.Account.OrderReport = lambda: [
        own,
        other,
        dict(own, BrokerId="foreign"),
        dict(own, Account=123),
        dict(own, Account="123"),
    ]
    api.Account.ExecReport = lambda: [
        dict(other, DealQtyN=1),
        dict(own, OrderFunc="F", MarketNoN="000012", DealQtyN=1, PriceN=100),
        dict(own, OrderNo="foreign-key", OrderFunc="F", MarketNoN="000013", DealQtyN=1, PriceN=100),
    ]
    api.Account.InventorySum = lambda: [
        dict(Account=a, BrokerID="office", Symbol="2330", NETQTY0="1", SALEQTY0="1")
        for a in accounts
    ]
    r = Report(tmp_path, "readonly")
    final = session.inspect_snapshot(api, api.chosen, r, "closing", accounts)
    assert (final["orders"], final["fills"], final["matched"], final["positions"]) == (1, 2, 1, 1)
    assert final["scope"]["OrderReport"] == dict(
        received=5, selected=1, other=1, conflict=2, unidentified=1
    )
    assert r.rows[-1]["status"] == "fail"


@pytest.mark.parametrize("field", ["account", "broker_id"])
def test_actual_scope_change_stops_before_next_query(tmp_path, field):
    api = FakeSDK()
    info = {"account": "private-account", "broker_id": "office"}
    api.login_info = lambda: {"證券": info}

    def drift():
        info[field] = "different"
        return []

    api.Account.OrderReport = drift
    api.Account.ExecReport = lambda: pytest.fail("queried after account changed")
    r = Report(tmp_path, "readonly")
    session.observe(api, r, "", "2330", 0)
    assert r.rows[-1]["id"] == "C09.account" and r.rows[-1]["status"] == "fail"
    assert not api.called and "opening" not in r.reconcile
