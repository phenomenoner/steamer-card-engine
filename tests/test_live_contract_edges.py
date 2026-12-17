"""Offline reproductions of the trading-outlet review findings. No real order transport."""

from contextlib import closing
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import os
import sqlite3
import threading

import pytest

from steamer_card_engine import live_admission as admission, live_recovery
from steamer_card_engine.acceptance_center import AcceptanceCenter
from steamer_card_engine.acceptance_report import Report, StopRun
from steamer_card_engine.acceptance_worker import watch_owner
from steamer_card_engine.live_journal import Journal, ledger
from steamer_card_engine.live_plan import Blocked, Plan, day_preset
from steamer_card_engine.live_rehearsal import Scenario
from test_acceptance_window import launcher
from test_live_acceptance import DAY, NOW, plan


@pytest.fixture()
def journal():
    with closing(sqlite3.connect(":memory:")) as con:
        yield Journal(con)


class History(Scenario):
    def get_trades(self, full=False):
        return self.trades if full else super().get_trades()


@pytest.mark.parametrize("phase", ["buy", "change", "sell", "after_call"])
def test_window_eof_disarms_before_uvicorn_teardown(tmp_path, journal, phase):
    center = AcceptanceCenter(tmp_path)
    key = center.active = "1" * 32
    folder = tmp_path / key
    folder.mkdir()
    app = SimpleNamespace(state=SimpleNamespace(workshop_v3=SimpleNamespace(acceptance=center)))
    server = launcher.WorkbenchServer(launcher.uvicorn.Config(app, log_config=None))
    outer, desktop = os.pipe()
    inner, service = os.pipe()
    event = threading.Event()
    center.process = SimpleNamespace(stdin=os.fdopen(service, "wb"))
    worker = threading.Thread(target=watch_owner, args=(inner, folder, event), daemon=True)
    worker.start()

    def close_window():
        nonlocal desktop
        os.close(desktop)
        desktop = None
        server.own_desktop_pipe(outer)
        # No server.close, teardown, or child.wait. Retain the live mock worker.
        assert center.closed and center.process.stdin.closed and server.should_exit
        assert event.wait(3) and (folder / "stop").exists()

    class Window(Scenario):
        def create_order(self, **kw):
            trade = super().create_order(**kw)
            if phase == "after_call":
                close_window()
                raise TimeoutError()
            return trade

    s = Window(
        plan(case="A" if phase == "change" else "B"), "cancel" if phase == "change" else "profit"
    )
    a = s.attempt(journal, stopped=event.is_set)

    def validate():
        if phase in journal.entries("demo") and desktop is not None:
            close_window()

    a.validate_new = validate
    try:
        if phase == "change":
            a.execute()
        else:
            with pytest.raises((Blocked, TimeoutError)):
                a.execute()
        assert desktop is None
        assert [k for k, _ in s.calls] == {
            "buy": [],
            "change": ["B", "D"],
            "sell": ["B"],
            "after_call": ["B"],
        }[phase]
        assert bool(journal.outstanding()) == (phase in ("sell", "after_call"))
    finally:
        if desktop is not None:
            os.close(desktop)
        center.process.stdin.close()
        worker.join(3)
        os.close(outer)
        os.close(inner)


def test_owner_lost_during_worker_creation(tmp_path, monkeypatch):
    center = AcceptanceCenter(tmp_path)
    published = threading.Event()

    class Process:
        stdout = None
        returncode = 0

        def __init__(self):
            self.stdin = SimpleNamespace(close=published.set)

        def wait(self):
            assert published.wait(3)

    def spawn(*args, **kwargs):
        center.disarm()
        return Process()

    from steamer_card_engine import acceptance_center

    monkeypatch.setattr(acceptance_center.subprocess, "Popen", spawn)
    center._spawn("trade", {"test": "synthetic"})
    assert published.is_set() and center.closed
    assert len(list(tmp_path.glob("*/stop"))) == 1


@pytest.mark.parametrize("where", ["inventory", "validation", "broker", "sell", "cancel"])
def test_nonpolicy_exceptions_never_debit_a_provably_unsent_buy(journal, where):
    class Broken(Scenario):
        def InventorySum(self, unit):
            if where == "inventory" and journal.outstanding():
                return None
            return super().InventorySum(unit)

        def create_order(self, **kw):
            t = super().create_order(**kw)
            if where == "broker":
                raise TimeoutError()
            return t

        def ExecReport(self):
            if where == "cancel" and "cancel_buy" in journal.entries("demo"):
                raise ValueError("before cancel")
            return super().ExecReport()

    s = Broken(plan(), "cancel" if where == "cancel" else "profit")
    a = s.attempt(journal)

    def validate():
        if where == "validation" or where == "sell" and s.calls:
            raise OSError()

    a.validate_new = validate
    with pytest.raises((Blocked, TimeoutError)):
        a.execute()
    invoked = where in ("broker", "sell", "cancel")
    assert [k for k, _ in s.calls] == (["B"] if invoked else [])
    assert bool(journal.outstanding()) == invoked
    assert journal.totals("test", DAY)["attempts"] == int(invoked)
    assert ("buy.not_called" in journal.entries("demo")) == (not invoked)
    if where in ("sell", "cancel"):
        assert ("sell" if where == "sell" else "cancel_buy") + ".not_called" in journal.entries(
            "demo"
        )


@pytest.mark.parametrize(
    "fault",
    [
        "no_witness",
        "pending_buy",
        "pending_sell",
        "late_buy",
        "late_sell",
        "late_credit",
        "late_page",
    ],
)
def test_check_independent_working_set_and_late_replies(journal, fault):
    class Pending(History):
        def InventorySum(self, unit):
            actual = self.position
            if fault in {"pending_buy", "pending_sell"}:
                self.position = 1000
                row = super().InventorySum(unit)[0]
                self.position = actual
                row.update(NETQTY0=0, SALEQTY0=0, I_ORDQTY0=0, I_MATQTY0=0)
                row["I_ORDQTY0" if fault == "pending_buy" else "O_ORDQTY9"] = 1000
                return [row]
            return super().InventorySum(unit)

        def get_trades(self, full=False):
            out = super().get_trades(full)
            entries = journal.entries("demo")
            if (
                fault == "late_buy"
                and "buy" in entries
                or fault == "late_sell"
                and "sell" in entries
            ):
                out = dict(
                    out, unknown=SimpleNamespace(order=SimpleNamespace(symbol=self.plan.symbol))
                )
            if "buy" in entries and fault == "late_credit":
                self._Credit.append(dict(self._Credit[0], DTCode="N"))
            if "buy" in entries and fault == "late_page":
                self._p.append(dict(Code="failure", Detail=[]))
            return out

    s = Pending(plan(), "profit")
    a = s.attempt(journal)
    if fault == "no_witness":
        a.broker.zero_witness = False
    with pytest.raises(Blocked):
        a.execute()
    assert [x for x, _ in s.calls] == (["B"] if fault == "late_sell" else [])


@pytest.mark.parametrize(
    "fault",
    [
        "ack",
        "market",
        "time",
        "above_ceiling",
        "new_fill",
        "no_original",
        "legacy",
        "cancel",
        "normal",
        "waiting",
        "after_prompt",
        "pending",
    ],
)
def test_restart_compares_original_receipts_and_rejects_out_of_range_fills(
    tmp_path, monkeypatch, fault
):
    first = History(plan(), "profit")
    base = tmp_path / "state"
    with ledger(base, exclusive=True) as db:
        push = db.record

        def intercept(run, key, **body):
            if key == "sell.fill" and fault in {"above_ceiling", "new_fill"}:
                raise OSError()
            if fault == "legacy":
                body.pop("receipt", None)
            push(run, key, **body)

        monkeypatch.setattr(db, "record", intercept)

        def fail(*a, **kw):
            raise OSError()

        monkeypatch.setattr(db, "settle", fail)
        with pytest.raises(OSError):
            first.attempt(db).execute()
    with ledger(base, exclusive=True) as db:
        run, _, p = db.outstanding()

        class After(History):
            def InventorySum(self, unit):
                view = super().InventorySum(unit)
                if fault == "pending":
                    self._p.append(
                        dict(Code="MS0000", Detail=[dict(Symbol=p.symbol, NETQTY0=1000)])
                    )
                return view

        h = After(p, "quiet")
        h.orders, h.fills, h.trades = first.orders, first.fills, first.trades
        if fault == "ack":
            h.orders[0]["CNT"] = "new"
            h.trades[h.orders[0]["OrderNo"]].operations[0].nid = "new"
        elif fault == "market":
            h.fills[0]["MarketNoN"] = "changed"
        elif fault == "time":
            h.fills[0]["ReportTimeN"] = "100000999999"
        elif fault == "above_ceiling":
            h.fills[1].update(Price="11.50", PriceN=11.50)
        elif fault == "no_original":
            h.trades.clear()
        b = h.attempt(db).broker
        b.zero_witness = False

        def user(report, options):
            assert options["readback"] and not h.calls
            assert fault in {"cancel", "waiting", "after_prompt", "normal", "new_fill"}
            if fault == "after_prompt":
                h.fills[0]["MarketNoN"] = "changed"
            if fault == "cancel":
                raise StopRun()
            if fault == "waiting":
                h.trades["new"] = SimpleNamespace(
                    order=SimpleNamespace(symbol=p.symbol),
                    order_status=SimpleNamespace(status="Submitted"),
                )
            return dict(challenge=options["challenge"], scope=options["scope"])

        monkeypatch.setattr(live_recovery, "prompt", user)
        r = Report(tmp_path, "recover")
        if fault in ("normal", "new_fill"):
            live_recovery.recover(r, b, db, run)
            assert not db.outstanding() and "recovered" in db.entries(run)
        else:
            with pytest.raises((Blocked, StopRun)):
                live_recovery.recover(r, b, db, run)
            assert db.outstanding() and "recovered" not in db.entries(run)
        assert not h.calls and not db.proofs("offline")


@pytest.mark.parametrize(
    "field", ["SubAccount", "OmniAccount", "Qty", "DealQty", "CNT", "MarketNoN", "gone", "repeat"]
)
def test_retired_history_cannot_mask_new_conflicts(journal, field):
    h = History(plan(), "profit")
    h.attempt(journal).execute()
    if field == "gone":
        h.orders.clear()
        h.fills.clear()
    elif field == "repeat":
        h.fills = [h.fills[1], h.fills[0], dict(h.fills[1])]
        h.orders.reverse()
    else:
        (h.fills if field in ("DealQty", "MarketNoN") else h.orders)[0][field] = "2"
    other = h.attempt(journal, run="after")
    if field == "repeat":
        other.broker.flat([])
    else:
        with pytest.raises(Blocked):
            other.broker.flat([])
    assert len(h.calls) == 2


@pytest.mark.parametrize("branch", ["stop", "profit", "expired", "bad_time", "missing"])
def test_delayed_fill_respects_report_time_before_callback_or_query(journal, branch):
    class Late(Scenario):
        def create_order(self, **kw):
            t = super().create_order(**kw)
            if kw["action"] == "B":
                if branch == "bad_time":
                    self.fills[0]["ReportTimeN"] = "130000000000"
                if branch == "missing":
                    self.fills[0].pop("ReportTimeN")
                self.branch = "timeout" if branch == "expired" else branch
                self.sleep(10.5 if branch == "expired" else 0.1)
                self.branch = "stop" if branch == "profit" else "profit"
                self.sleep(0.3)
            return t

    h = Late(plan(), "profit")
    a = h.attempt(journal)
    h.emit = lambda *args: None
    if branch in ("bad_time", "missing"):
        with pytest.raises(Blocked):
            a.execute()
        assert journal.outstanding() and len(h.calls) == 1
    else:
        a.execute()
        assert a.winner == ("timeout" if branch == "expired" else branch)
        assert a.closed and len(h.calls) == 2


@pytest.mark.parametrize("branch", ["profit", "stop", "lost", "stale"])
def test_expiry_waits_for_valid_time_order_and_latches_known_trade_gaps(journal, branch):
    class Late(Scenario):
        def create_order(self, **kw):
            t = super().create_order(**kw)
            if kw["action"] == "B":
                self.elapsed = 9
                self.tick()
                self.elapsed = 10.05
                self.late = True
            return t

        def sleep(self, seconds):
            if not getattr(self, "late", False):
                return super().sleep(seconds)
            self.elapsed += seconds
            if branch == "lost":
                return
            if self.elapsed < 10.22:
                return
            at = NOW + timedelta(seconds=6.5 if branch == "stale" else 9.9)
            # A genuine trade with pre-expiry exchange time arrives after
            # the local deadline. A later quote must not erase it.
            self.feed.receive(
                SimpleNamespace(
                    symbol=self.plan.symbol,
                    exchange="TWSE",
                    data_type=2,
                    simtrade=0,
                    datetime=at.time().isoformat(),
                    volume=1,
                    close=10.30 if branch == "profit" else 10.10,
                )
            )
            self.late = False
            self.tick()

    host = Late(plan(), "timeout")
    a = host.attempt(journal)
    if branch in {"stale", "lost"}:
        with pytest.raises(Blocked):
            a.execute()
        assert journal.outstanding() and [side for side, _ in host.calls] == ["B"]
        if branch == "stale":
            assert host.feed.failed.is_set()
    else:
        a.execute()
        assert a.winner == branch and [side for side, _ in host.calls] == ["B", "S"]
        assert a.closed and not journal.outstanding()


@pytest.mark.parametrize(
    "change",
    [
        {"preset": "other"},
        {"budget": 1000},
        {"cash": 50000},
        {"symbol": "2323"},
        {"case": "C"},
        {"station": "test"},
        {"attempts": True},
        {"limit": "11.35"},
        {"profit": 3},
        {"loss": 3},
        {"hold": 31},
        {"account": ""},
        {"approve": True},
    ],
)
def test_quick_profile_is_sealed_and_expires(change):
    data = day_preset(DAY)
    assert data and data != day_preset(DAY + timedelta(days=1))
    assert not day_preset(DAY + timedelta(days=2))
    with pytest.raises(ValueError):
        Plan.parse(dict(data, **change), DAY)
    with pytest.raises(ValueError):
        Plan.parse(data, DAY + timedelta(days=1))


def test_quick_preview_uses_a_ceiling_never_authorizes_the_ceiling_itself(journal):
    p = Plan.parse(day_preset(DAY), DAY)
    assert p.estimate()["reserve"] == 224 and p.estimate()["principal"] == 11320
    assert p.at_ask(Decimal("11.05")).estimate()["reserve"] == 223
    assert p.at_ask(Decimal("11.05")).stamp != p.stamp
    with pytest.raises(Blocked):
        p.at_ask(Decimal("11.35"))
    with pytest.raises(Blocked):
        p.at_ask(Decimal("8.99"))
    h = Scenario(p, "profit")
    b = h.attempt(journal).broker
    with pytest.raises(Blocked):
        b.dispatch("buy", None, p.limit, lambda: pytest.fail("not bound"))
    assert not h.calls


def test_quick_preview_in_session_and_overnight(tmp_path, monkeypatch):
    from contextlib import nullcontext

    with ledger(tmp_path / "private") as db:
        monkeypatch.setattr(admission, "review_approved", lambda v, plan: v == "good")
        monkeypatch.setattr(admission, "desktop_enabled", lambda: True)
        monkeypatch.setattr(admission, "current_version", lambda: "good")
        monkeypatch.setattr(admission, "ledger", lambda: nullcontext(db))
        monkeypatch.setattr(admission, "taipei", lambda: NOW)
        quick = admission.summary()["preset"]
        preview, data = admission.preview(quick, tmp_path)
        assert preview and data["token"] and not data["blocked"]
        assert len(data["rehearsal"]) == 4 and not db.outstanding()
        with pytest.raises(Blocked):
            preview.consume({"token": data["token"]}, NOW + timedelta(days=1))
        monkeypatch.setattr(admission, "taipei", lambda: NOW.replace(hour=8))
        closed, detail = admission.preview(quick, tmp_path)
        assert not closed and not detail["token"] and any("09:01" in s for s in detail["blocked"])
        monkeypatch.setattr(admission, "taipei", lambda: NOW + timedelta(days=1))
        assert admission.summary()["preset"] != quick
        monkeypatch.setattr(admission, "taipei", lambda: NOW + timedelta(days=2))
        assert "preset" not in admission.summary()


@pytest.mark.parametrize("high", [True, False])
def test_price_after_confirmed_buy_reduction(journal, high):
    class Amended(Scenario):
        def update_order(self, number, price):
            t = super().update_order(number, price)
            self._event(t, "F", float(self.plan.limit) if high else price)
            self.branch = "profit"
            return t

    s = Amended(plan(case="A"), "cancel")
    a = s.attempt(journal)
    if high:
        with pytest.raises(Blocked):
            a.execute()
        assert journal.outstanding() and [k for k, _ in s.calls] == ["B", "M"]
    else:
        a.execute()
        assert a.tickets[0].fill == Decimal("10.15") and a.closed


def test_version_also_covers_mandatory_admission_inputs(monkeypatch):
    if not admission.DESKTOP.is_file():
        pytest.skip("requires local desktop build")
    version = admission.current_version()
    original = Path.read_bytes
    for name in ("superpy_contract.py", "tw-paper-authority.json", "workshop_catalog.json"):

        def altered(self, name=name):
            return original(self) + (b" changed" if self.name == name else b"")

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", altered)
            assert admission.current_version() != version
