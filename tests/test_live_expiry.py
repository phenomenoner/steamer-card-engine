"""The historical supervised round. Pure fixtures, never a broker connection."""

from contextlib import closing, nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import sqlite3
import os
from types import SimpleNamespace

import pytest

from steamer_card_engine import live_admission as admission
from steamer_card_engine.live_journal import Journal
from steamer_card_engine.live_plan import Blocked, Plan, TZ, canonical, day_preset
from steamer_card_engine.live_rehearsal import Scenario, rehearse

DAY = date(2026, 12, 11)
VERSION = "a" * 64
START = datetime(2026, 12, 11, 10, tzinfo=TZ)


def fixed():
    return Plan.parse(day_preset(DAY), DAY).at_ask(Decimal("11.00"))


@pytest.fixture
def journal():
    with closing(sqlite3.connect(":memory:")) as conn:
        yield Journal(conn)


def test_only_the_new_profile_and_bound_price_can_use_the_timer():
    data = day_preset(DAY)
    plan = Plan.parse(data, DAY)
    assert plan.profile_stamp() == plan.stamp == fixed().profile_stamp()
    assert plan.estimate()["reserve"] == 224 and plan.estimate()["principal"] == 11320
    assert fixed().exits(Decimal("11")) == (Decimal("11.10"), Decimal("10.90"), Decimal("10.85"))
    assert [r["branch"] for r in rehearse(plan)] == ["cancel", "profit", "stop", "timeout", "book"]
    assert not day_preset(DAY + timedelta(days=1))
    for changed in (
        dict(expiry="print"),
        dict(attempts=True),
        dict(preset="other"),
        dict(cash=99999),
        dict(symbol="2330"),
    ):
        with pytest.raises(ValueError):
            Plan.parse({**data, **changed}, DAY)
    for wrong in [DAY - timedelta(days=1), DAY + timedelta(days=1)]:
        with pytest.raises(ValueError):
            Plan.parse(data, wrong)
    # The price-fixed representation is never a browser input.
    with pytest.raises(ValueError):
        Plan.parse(fixed().data(), DAY)
    assert Plan.restore(fixed().data(), DAY) == fixed()
    for variation in (
        dict(loss=3),
        dict(limit="11.35"),
        dict(attempts=2),
        dict(station="test"),
        dict(case="C"),
    ):
        with pytest.raises((Blocked, ValueError)):
            Plan.restore({**fixed().data(), **variation}, DAY)
    assert replace(fixed(), hold=60).profile_stamp() is None
    assert replace(fixed(), expiry=None).profile_stamp() is None
    assert replace(fixed(), limit=Decimal("11.35")).profile_stamp() is None


def local_record():
    return dict(
        purpose="supervised-preflight-v1",
        day=str(DAY),
        version=VERSION,
        profile=fixed().profile_stamp(),
        station="production",
        symbol="6116",
        case="B",
        attempts=1,
    )


def test_review_is_informational_and_local_preflight_permission_cannot_be_broadened(
    tmp_path, monkeypatch, journal
):
    monkeypatch.setattr(admission, "BASE", tmp_path)
    monkeypatch.setattr(admission, "desktop_enabled", lambda: True)
    monkeypatch.setattr(admission, "current_version", lambda: VERSION)
    monkeypatch.setattr(admission, "ledger", lambda: nullcontext(journal))
    monkeypatch.setattr(admission, "taipei", lambda: START)
    monkeypatch.setattr(admission, "review_approved", lambda v, p: True)
    (tmp_path / "production-review.json").touch()
    data = day_preset(DAY)
    profile = Plan.parse(data, DAY)
    path = tmp_path / admission.SUPERVISED_FILE
    slot = admission.summary()["window"]
    assert slot["reviewed"] and not slot["admitted"]
    assert admission.preview(data, tmp_path)[0] is None
    for changes in [
        dict(attempts=2),
        dict(day="2026-12-12"),
        dict(symbol="2330"),
        dict(profile="wrong"),
        dict(station="test"),
        dict(case="C"),
        dict(extra=True),
        dict(attempts=True),
        dict(version="x" * 64),
    ]:
        path.write_text(canonical({**local_record(), **changes}), encoding="ascii")
        assert not admission.production_admitted(VERSION, profile)
    path.write_text(canonical(local_record()), encoding="ascii")
    monkeypatch.setattr(admission, "review_approved", lambda v, p: False)
    assert admission.production_admitted(VERSION, profile)
    assert admission.production_admitted(VERSION, fixed())
    assert not admission.production_admitted("b" * 64, profile)
    for changes in [
        dict(expiry=None),
        dict(station="test"),
        dict(attempts=2),
        dict(day=DAY + timedelta(days=1)),
        dict(symbol="2330"),
        dict(limit=Decimal("11.35")),
    ]:
        assert not admission.production_admitted(VERSION, replace(fixed(), **changes))
    custom = fixed().data()
    custom.pop("expiry")
    assert admission.preview(custom, tmp_path)[0] is None
    with pytest.raises(ValueError):
        admission.preview(dict(data, admitted=True), tmp_path)
    active, view = admission.preview(data, tmp_path)
    assert active and view["token"] and not view["blocked"]
    path.write_bytes(b"{}")
    assert admission.restrictions(profile, journal, tmp_path, VERSION, START)
    assert not journal.outstanding() and not journal.totals("production", DAY)["attempts"]


def test_after_hours_preparation_open_and_expiry_use_server_time(tmp_path, monkeypatch, journal):
    monkeypatch.setattr(admission, "desktop_enabled", lambda: True)
    monkeypatch.setattr(admission, "BASE", tmp_path)
    monkeypatch.setattr(admission, "ledger", lambda: nullcontext(journal))
    monkeypatch.setattr(admission, "current_version", lambda: VERSION)
    (tmp_path / admission.SUPERVISED_FILE).write_text(canonical(local_record()), encoding="ascii")
    for now, phase in [
        (START - timedelta(hours=18), "before"),
        (START.replace(hour=9, minute=0, second=59), "before"),
        (START.replace(hour=9, minute=1), "open"),
        (START.replace(hour=13, minute=17, second=59), "open"),
        (START.replace(hour=13, minute=18), "ended"),
    ]:
        monkeypatch.setattr(admission, "taipei", lambda now=now: now)
        state = admission.summary()
        assert state["window"]["phase"] == phase and state["window"]["admitted"]
        assert not state["window"]["reviewed"] and state["window"]["supervised"]
        assert state["window"]["day"] == str(DAY)
        if now.date() != DAY:
            assert "preset" not in state and state["upcoming"] == day_preset(DAY)
            with pytest.raises(ValueError):
                admission.preview(day_preset(DAY), tmp_path)
            continue
        active, preview = admission.preview(state["preset"], tmp_path)
        assert bool(active) == bool(preview["token"]) == (phase == "open")
        assert len(preview["rehearsal"]) == 5
    monkeypatch.setattr(admission, "taipei", lambda: START + timedelta(days=1))
    assert "preset" not in admission.summary()
    assert not journal.outstanding()


def test_quiet_tape_and_healthy_book_choose_only_one_authorised_sell(journal):
    s = Scenario(fixed(), "book")
    a = s.attempt(journal)
    a.execute()
    assert a.closed and a.winner == "timeout" and a.timed_book is not None
    assert [k for k, _ in s.calls] == ["B", "S"]
    assert 33 <= s.calls[-1][1] < 33.11
    assert s.trades["demoS6116"].order.price == 10.85
    assert a.callbacks_complete() and not s.position and not journal.outstanding()
    assert journal.entries("demo")["sell"]["winner"] == "timeout"
    assert journal.totals("production", DAY)["attempts"] == 1
    before = list(s.calls)
    with pytest.raises(Blocked, match="次數"):
        s.attempt(journal, run="twice").execute()
    assert s.calls == before


@pytest.mark.parametrize(
    "problem",
    [
        "stale",
        "early",
        "no_bid",
        "below_floor",
        "no_depth",
        "pending",
        "unverified",
        "missing",
        "disconnect",
        "unknown_tick",
        "clock_step",
    ],
)
def test_insufficient_evidence_never_becomes_a_timer_order(journal, problem):
    class Gap(Scenario):
        def tick(self):
            if not self.position:
                return super().tick()
            if problem == "stale":
                return
            super().tick()
            if self.elapsed < 30:
                return
            if problem == "disconnect":
                self.disconnect()
            if problem == "missing":
                self.feed.failed.set()
            if problem == "pending":
                self.feed.stream_idle = lambda: False
            if problem == "unverified":
                self.feed.stream_idle = None
            if problem == "clock_step":
                self.now = lambda: START + timedelta(seconds=self.elapsed + 2)
            if problem == "early":
                _, _, bid, ask = self.feed.book
                self.feed.book = (START + timedelta(seconds=29), 29, bid, ask)
            if problem in {"below_floor", "no_bid", "no_depth"}:
                self.feed.receive(
                    SimpleNamespace(
                        symbol="6116",
                        exchange="TWSE",
                        datetime=self.now().time().isoformat(),
                        data_type=1,
                        simtrade=0,
                        bid_prices=[10.80 if problem == "below_floor" else 10.95],
                        ask_prices=[11],
                        bid_volumes=[0 if problem == "no_bid" else 1],
                        ask_volumes=[0 if problem == "no_depth" else 1],
                    )
                )
            if problem == "unknown_tick":
                self.feed.ticks.clear()

    s = Gap(fixed(), "book")
    a = s.attempt(journal)
    with pytest.raises(Blocked):
        a.execute()
    assert [k for k, _ in s.calls] == ["B"] and s.position == 1000
    assert journal.outstanding()[2] == fixed() and "sell" not in journal.entries("demo")
    assert not a.status()["safe"] and not a.status()["timedBook"]


@pytest.mark.parametrize(
    "fault", ["bid", "age", "pending", "stop", "late_trade", "wrong_inventory", "disconnect"]
)
def test_recheck_the_exit_after_the_sell_intent(journal, monkeypatch, fault):
    s = Scenario(fixed(), "book")
    stopped = False
    a = s.attempt(journal, stopped=lambda: stopped)
    write = journal.intent

    def change(run, action, **kwargs):
        nonlocal stopped
        write(run, action, **kwargs)
        assert action == "sell" and kwargs["winner"] == "timeout"
        if fault == "bid":
            at, received, _, ask = s.feed.book
            s.feed.book = at, received, Decimal("10.80"), ask
        if fault == "age":
            s.elapsed += 3.01
        if fault == "pending":
            s.feed.stream_idle = lambda: False
        if fault == "stop":
            stopped = True
        if fault == "late_trade":
            # A previously unseen pre-deadline tick may not be discarded
            # just because the timer intent is durable.
            from steamer_card_engine.live_signals import TradeTick

            s.feed.sequence += 1
            s.feed.ticks.append(
                TradeTick(s.feed.sequence, 29, START + timedelta(seconds=29), Decimal("11.10"))
            )
        if fault == "wrong_inventory":
            s.position = 0
        if fault == "disconnect":
            s.disconnect()

    monkeypatch.setattr(journal, "intent", change)
    with pytest.raises(Blocked):
        a.execute()
    assert [k for k, _ in s.calls] == ["B"] and journal.outstanding()
    assert "sell.not_called" in journal.entries("demo") and not a.closed


def test_timeout_sell_no_fill_is_cancelled_once_and_never_called_flat(journal):
    class NoSale(Scenario):
        def create_order(self, **kw):
            if kw["action"] == "S":
                self.branch = "cancel"
            result = super().create_order(**kw)
            self.branch = "book"
            return result

    s = NoSale(fixed(), "book")
    a = s.attempt(journal)
    with pytest.raises(Blocked, match="出場未成交"):
        a.execute()
    assert [k for k, _ in s.calls] == ["B", "S", "D"]
    assert journal.outstanding() and s.position == 1000 and not a.closed
    assert a.status()["remaining"] == 1000


def test_other_plan_does_not_inherit_book_exit(journal):
    s = Scenario(replace(fixed(), expiry=None), "book")
    a = s.attempt(journal)
    with pytest.raises(Blocked, match="到期時行情不完整"):
        a.execute()
    assert len(s.calls) == 1 and s.position == 1000 and journal.outstanding()


@pytest.mark.parametrize("ready", [35, 41, None])
def test_quiet_exit_waits_briefly_without_moving_the_floor_or_using_a_stale_book(journal, ready):
    class Delayed(Scenario):
        def tick(self):
            if not self.position or (ready is not None and self.elapsed >= ready):
                super().tick()

    s = Delayed(fixed(), "book")
    a = s.attempt(journal)
    if ready == 35:
        a.execute()
        assert a.closed and a.timed_book and s.calls[-1][0] == "S"
        assert 35 <= s.calls[-1][1] < 35.11
        assert s.trades["demoS6116"].order.price == 10.85
    else:
        with pytest.raises(Blocked, match="到期後未能及時核對"):
            a.execute()
        assert 40 <= s.elapsed < 40.11
        assert [kind for kind, _ in s.calls] == ["B"] and journal.outstanding()


@pytest.mark.parametrize("delay", [0.85, 1.0, 1.25, 1.8])
def test_quiet_sale_has_time_for_one_complete_final_readback(journal, delay):
    reads = []

    class Slow(Scenario):
        def wait(self, query):
            if self.position and a.winner:
                reads.append(query)
                self.sleep(delay)  # Quotes keep arriving, without a new trade.

        def InventorySum(self, unit):
            self.wait("inventory")
            return super().InventorySum(unit)

        def TSECreditInfo(self, symbol):
            self.wait("credit")
            return super().TSECreditInfo(symbol)

        def OrderReport(self):
            self.wait("orders")
            return super().OrderReport()

        def ExecReport(self):
            self.wait("fills")
            return super().ExecReport()

    s = Slow(fixed(), "book")
    a = s.attempt(journal)
    if delay < 1.8:
        a.execute()
        assert a.closed and not s.position and not journal.outstanding()
        assert [k for k, _ in s.calls] == ["B", "S"]
        assert 33 + delay * 4 <= s.calls[-1][1] < 40
        assert s.trades["demoS6116"].order.price == 10.85
    else:
        with pytest.raises(Blocked):
            a.execute()
        assert s.elapsed >= 40 and s.position == 1000 and journal.outstanding()
        assert [k for k, _ in s.calls] == ["B"] and not a.closed
        assert "sell.not_called" in journal.entries("demo")
    assert sorted(reads) == ["credit", "fills", "inventory", "orders"]


@pytest.mark.parametrize("branch", ["timeout", "book"])
def test_new_quotes_during_slow_eligibility_query_cannot_extend_expiry(journal, branch):
    class AtDeadline(Scenario):
        def TSECreditInfo(self, symbol):
            if self.position:
                self.sleep(40 - self.elapsed)
            return super().TSECreditInfo(symbol)

    s = AtDeadline(fixed(), branch)
    a = s.attempt(journal)
    with pytest.raises(Blocked):
        a.execute()
    assert a.winner == "timeout" and s.position == 1000
    assert [k for k, _ in s.calls] == ["B"] and journal.outstanding()
    assert "sell.not_called" in journal.entries("demo")


@pytest.mark.parametrize("lost", [False, True])
def test_on_time_dispatch_with_slow_or_missing_return_is_never_an_unsent_sale(journal, lost):
    class Late(Scenario):
        def create_order(self, **kwargs):
            result = super().create_order(**kwargs)
            if kwargs["action"] == "S":
                self.sleep(8)
                if lost:
                    raise TimeoutError()
            return result

    s = Late(fixed(), "book")
    a = s.attempt(journal)
    if lost:
        with pytest.raises(TimeoutError):
            a.execute()
    else:
        a.execute()
    assert [k for k, _ in s.calls] == ["B", "S"] and s.calls[-1][1] < 40 < s.elapsed
    assert "sell.not_called" not in journal.entries("demo")
    assert ("flat" in journal.entries("demo")) is not lost
    assert a.closed is not lost and bool(journal.outstanding()) is lost


def test_revoked_new_order_permission_does_not_stop_owned_cancel(journal):
    s = Scenario(fixed(), "cancel")
    a = s.attempt(journal)

    def check():
        if s.calls:
            raise Blocked("revoked")

    a.validate_new = check
    a.execute()
    assert [k for k, _ in s.calls] == ["B", "D"]
    assert a.closed and not journal.outstanding()


@pytest.fixture(scope="module")
def hidden_tk():
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    try:
        yield root
    finally:
        root.destroy()


@pytest.mark.skipif(os.name != "nt", reason="Native Windows gesture")
@pytest.mark.parametrize(
    "action",
    [
        "hold",
        "tap",
        "drag",
        "lost_focus",
        "too_long",
        "timeout",
        "stop",
        "unread",
        "outside",
        "outside_press",
    ],
)
def test_native_button_requires_one_deliberate_gesture(tmp_path, monkeypatch, action, hidden_tk):
    import tkinter as tk
    from steamer_card_engine import acceptance_prompt as native

    monkeypatch.chdir(tmp_path)

    def hidden():
        window = tk.Toplevel(hidden_tk)
        window.withdraw()
        return window

    monkeypatch.setattr(tk, "Tk", hidden)
    now = 0.0
    monkeypatch.setattr(native, "time", SimpleNamespace(monotonic=lambda: now))
    callbacks = {}
    actual_bind = tk.Misc.bind

    def capture(self, sequence=None, func=None, add=None):
        if func and isinstance(self, (tk.Button, tk.Toplevel)):
            callbacks[sequence] = func
        return actual_bind(self, sequence, func, add)

    monkeypatch.setattr(tk.Misc, "bind", capture)

    def check(window):
        nonlocal now
        (frame,) = window.winfo_children()
        (panel,) = [w for w in frame.winfo_children() if isinstance(w, tk.Text)]
        (button,) = [
            b
            for w in frame.winfo_children()
            for b in w.winfo_children()
            if isinstance(b, tk.Button)
        ]
        assert "6116" in button.cget("text") and "正式實單" in button.cget("text")
        assert not button.cget("command") and not window.bind("<Return>")
        assert panel.cget("state") == "disabled" and "聲明三" in panel.get("1.0", "end")
        assert window.winfo_reqwidth() <= window.winfo_screenwidth()
        monkeypatch.setattr(window, "focus_displayof", lambda: button)
        monkeypatch.setattr(window, "winfo_viewable", lambda: 1)
        monkeypatch.setattr(panel, "yview", lambda: (0.1, 0.7 if action == "unread" else 1.0))
        monkeypatch.setattr(button, "winfo_width", lambda: 250)
        monkeypatch.setattr(button, "winfo_height", lambda: 40)
        press = SimpleNamespace(x=20, y=10)
        outside = SimpleNamespace(x=-1, y=10)
        callbacks["<ButtonPress-1>"](outside if action == "outside_press" else press)
        now = {"tap": 0.999, "timeout": 120, "too_long": 8}.get(action, 1.05)
        if action == "drag":
            callbacks["<Leave>"](outside)
        if action == "lost_focus":
            callbacks["<FocusOut>"](press)
        if action == "stop":
            (tmp_path / "stop").touch()
        callbacks["<ButtonRelease-1>"](outside if action == "outside" else press)
        if action != "hold":
            assert window.winfo_exists()
            window.destroy()

    monkeypatch.setattr(tk.Toplevel, "mainloop", check)
    result = native.prompt(
        dict(
            stage="confirm",
            title="離線",
            production=True,
            detail="限價試算\n" * 30,
            scope="offline-only",
            challenge="placeholder",
            hold_symbol="6116",
            checks=["聲明一", "聲明二", "聲明三"],
        ),
        120,
    )
    assert result == (
        dict(scope="offline-only", challenge="placeholder", gesture="hold")
        if action == "hold"
        else None
    )
