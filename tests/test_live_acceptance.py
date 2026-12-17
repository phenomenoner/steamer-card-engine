"""Synthetic local evidence only. No broker imports or login."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
import sqlite3
from types import SimpleNamespace as Row

import pytest

from steamer_card_engine import live_admission as gates, live_session
from steamer_card_engine.acceptance_center import AcceptanceCenter
from steamer_card_engine.acceptance_report import Report, StopRun
from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.live_broker import eligibility
from steamer_card_engine.live_journal import Journal, ledger
from steamer_card_engine.live_plan import Blocked, Plan, TZ, expense
from steamer_card_engine.live_recovery import recover
from steamer_card_engine.live_rehearsal import Scenario, rehearse
from steamer_card_engine.live_signals import TradeTick, decide

DAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 10, 0, tzinfo=TZ)


def settings(**changes):
    return dict(
        dict(
            station="test",
            case="B",
            symbol="1234",
            limit="10.20",
            trigger=None,
            profit=2,
            loss=2,
            hold=10,
            budget=500,
            cash=11000,
            turnover=25000,
            attempts=1,
        ),
        **changes,
    )


def plan(**changes):
    return Plan.parse(settings(**changes), DAY)


@pytest.fixture()
def db():
    con = sqlite3.connect(":memory:")
    yield Journal(con)
    con.close()


def test_ticks_budget_and_no_profit_credit():
    p = plan(limit="10.00")
    assert p.estimate() == dict(
        target="10.10",
        stop="9.98",
        floor="9.97",
        principal=10020,
        reserve=100,
        notional=20100,
        change=None,
    )
    assert plan().estimate()["reserve"] == 221
    assert plan(loss=3).estimate()["reserve"] == 270
    assert plan().estimate(D("11.20"))["notional"] == 21400
    assert expense(D("10.2"), D("10.3")) == 71
    prior = dict(attempts=1, cost=280, turnover=20500)
    assert len(plan(cash=10000).barriers(prior)) == 4
    assert not plan(attempts=2, turnover=42000, budget=501).barriers(prior)


@pytest.mark.parametrize(
    "bad",
    [
        dict(station="production", case="A"),
        dict(qty=2),
        dict(account="bad"),
        dict(approved=True),
        dict(trigger="9.50"),
        dict(case="C"),
        dict(case="C", trigger="11"),
        dict(symbol="0050"),
        dict(symbol="9101"),
        dict(symbol="１234"),
        dict(profit=0),
        dict(loss=True),
        dict(cash=0),
        dict(budget=1.2),
        dict(attempts=4),
        dict(hold=1000),
        dict(limit="10.01"),
        dict(limit="9e0"),
        dict(limit=10),
        dict(station="sim"),
        dict(case="D"),
        dict(limit="13"),
        dict(limit="8.99"),
        dict(stop=None),
    ],
)
def test_reject_unknown_or_out_of_scope(bad):
    with pytest.raises(ValueError):
        plan(**bad)


def test_window():
    p = plan()
    p.check_clock(NOW)
    p.check_clock(NOW.replace(hour=13, minute=23), False)
    for now in (NOW.replace(hour=9), NOW.replace(hour=13, minute=18), NOW + timedelta(days=1)):
        with pytest.raises(Blocked):
            p.check_clock(now)
    with pytest.raises(Blocked):
        p.check_clock(NOW.replace(hour=13, minute=24), False)


@pytest.mark.parametrize("case", ["A", "B", "C"])
def test_rehearsal_has_no_effect_on_ledger(db, case):
    p = plan(case=case, trigger="10.10" if case == "C" else None)
    results = rehearse(p)
    assert len(results) == (5 if case == "C" else 4)
    assert results[0]["actions"] == (["B", "M", "D"] if case == "A" else ["B", "D"])
    assert results[1]["actions"] == ["B", "S"]
    assert results[2]["cost"] == 221
    assert results[3]["branch"] == "timeout"
    if case == "C":
        assert results[-1]["actions"] == []
    assert not db.proofs("offline") and not db.outstanding()
    assert not db.totals("test", DAY)["attempts"]


@pytest.mark.parametrize("low_at,high_at", [(-0.2, -0.1), (-0.1, 0.3), (0, 0.2), (0.1, 0.2)])
def test_conditional_crossing_requires_two_new_exchange_prints(db, low_at, high_at):
    class Late(Scenario):
        def sleep(self, seconds):
            if self.elapsed > 0:
                return super().sleep(seconds)
            self.elapsed = 1.1
            for lag, price in [(low_at, "10.05"), (high_at, "10.10")]:
                self.feed.receive(
                    Row(
                        symbol=self.plan.symbol,
                        exchange="TWSE",
                        data_type=2,
                        datetime=(NOW + timedelta(seconds=lag)).time().isoformat(),
                        simtrade=0,
                        close=price,
                        volume=1,
                    )
                )

    host = Late(plan(case="C", station="production", trigger="10.10"), "profit")
    # A pre-approval low must not be the lower leg. Make room for delayed
    # pre-approval prints while preserving exchange time order.
    host.elapsed = -0.3
    attempt = host.attempt(db)
    host.elapsed = 0
    attempt.execute()
    assert attempt.closed and not db.outstanding()
    assert [c[0] for c in host.calls] == (["B", "S"] if low_at > 0 else [])
    assert db.totals("production", DAY)["attempts"] == int(low_at > 0)


def test_first_tick_and_simultaneous_expiry():
    p = plan()
    later = NOW + timedelta(seconds=1)
    up = TradeTick(1, 2, NOW, D("10.30"))
    down = TradeTick(2, 3, NOW, D("10.10"))
    assert decide(p, p.limit, [up, down], NOW, later) == "profit"
    assert decide(p, p.limit, [down, up], NOW, later) == "stop"
    assert decide(p, p.limit, [up], NOW, NOW) == "timeout"
    assert decide(p, p.limit, [down], NOW, NOW) == "stop"
    assert decide(p, p.limit, [replace(down, at=later)], later, NOW) == "timeout"


def test_one_intent_one_effect_and_spacing(db):
    s = Scenario(plan(case="A"), "cancel")
    a = s.attempt(db)
    a.execute()
    assert a.closed and a.callbacks_complete() and not db.outstanding()
    assert [k for k, _ in s.calls] == ["B", "M", "D"]
    assert all(b[1] - a[1] > 1 for a, b in zip(s.calls, s.calls[1:]))
    assert db.totals("test", DAY) == dict(attempts=1, cost=0, turnover=0)
    with pytest.raises(Blocked):
        a.execute()
    second = Scenario(plan(symbol="2345"), "profit")
    with pytest.raises(Blocked, match="次數"):
        second.attempt(db, run="next").execute()
    assert not second.calls


def test_protection_is_durable_and_single(db):
    s = Scenario(plan(), "stop")
    a = s.attempt(db)
    a.execute()
    entries = db.entries("demo")
    assert entries["sell"]["winner"] == "stop" and entries["sell"]["price"] == "10.05"
    assert a.closed and a.cost == 221
    assert db.totals("test", DAY) == dict(attempts=1, cost=221, turnover=20250)
    with pytest.raises(Blocked):
        db.intent("demo", "sell", winner="profit")
    assert set(entries["flat"]["receipts"]) == set(db.retired(a.broker.identity, DAY))


def test_real_journal_crash_and_cross_session_exclusion(tmp_path):
    s = Scenario(plan(), "profit")
    with ledger(tmp_path, exclusive=True) as db:
        with pytest.raises(ProgramError):
            with ledger(tmp_path, exclusive=True):
                pytest.fail("second owner")
        a = s.attempt(db)
        db.begin("lost", s.plan, a.broker.identity, "v", a.broker.high, {"price": "10.20"})
    with ledger(tmp_path, exclusive=True) as db:
        assert db.outstanding()[0] == "lost"
        assert db.totals("test", DAY)["cost"] == 221
        other = Scenario(plan(station="production"), "profit")
        with pytest.raises(Blocked):
            other.attempt(db, run="b").execute()
        assert not other.calls and not db.proofs("v")


def test_ledger_failure_before_dispatch(db, monkeypatch):
    def fail(*args, **kw):
        raise OSError("no space")

    s = Scenario(plan(), "profit")
    a = s.attempt(db)
    monkeypatch.setattr(db, "_append", fail)
    with pytest.raises(OSError):
        a.execute()
    assert not s.calls and not db.outstanding()


def test_cancel_pending_only_when_owned_on_stop(db):
    s = Scenario(plan(case="A"), "cancel")
    a = s.attempt(db, stopped=lambda: bool(s.calls))
    a.execute()
    assert [k for k, _ in s.calls] == ["B", "D"]
    assert a.closed and not db.outstanding()


def test_stop_after_fill_never_places_new_order(db):
    s = Scenario(plan(), "profit")
    a = s.attempt(db, stopped=lambda: bool(s.calls))
    with pytest.raises(Blocked, match="接手"):
        a.execute()
    assert [k for k, _ in s.calls] == ["B"]
    assert db.outstanding() and a.status()["remaining"] == 1000


def test_unfilled_exit_keeps_whole_exposure(db):
    s = Scenario(plan(), "residual")
    a = s.attempt(db)
    with pytest.raises(Blocked, match="出場未成交"):
        a.execute()
    assert [k for k, _ in s.calls] == ["B", "S", "D"]
    assert s.position == 1000 and db.outstanding()
    assert not a.closed


@pytest.mark.parametrize(
    "kind", ["account", "branch", "station", "disconnected", "position", "backfill"]
)
def test_session_and_inventory_guard(db, kind):
    s = Scenario(plan(), "profit")
    a = s.attempt(db)
    if kind == "account":
        s._account = "someone_else"
    if kind == "branch":
        s._broker_id = "elsewhere"
    if kind == "station":
        s.simulation = False
    if kind == "disconnected":
        s.disconnect()
    if kind == "position":
        s.position = 1000
    if kind == "backfill":
        s._show = False
    with pytest.raises(Blocked):
        a.execute()
    assert not s.calls


@pytest.mark.parametrize(
    "change",
    [
        {"StockNo": "9999"},
        {"DTCode": "N"},
        {"StockType": "99"},
        {"Currency": "USD"},
        {"Market": "0"},
        {"TradeUnit": 100},
        {"DealStatus": "!"},
        {"BrokerWarn": "X"},
        {"MarketControl": "?"},
        {"ErrCode": "1"},
    ],
)
def test_eligibility(change):
    s = Scenario(plan(), "profit")
    table = s.TSECreditInfo("1234")
    assert eligibility(table, "1234") == "Y"
    table[0].update(change)
    with pytest.raises(Blocked):
        eligibility(table, "1234")


def test_tick_filter_and_generation(db):
    s = Scenario(plan(), "profit")
    a = s.attempt(db)
    f = a.broker.feed
    assert f.sample().last.sequence == 1
    q = Row(
        symbol="1234",
        exchange="TWSE",
        datetime="10:00:00",
        close=10.20,
        volume=1,
        data_type=2,
        simtrade=1,
    )
    f.receive(q)
    q.simtrade, q.exchange = 0, "TWSEOdd"
    f.receive(q)
    assert f.sample() is None
    q.exchange, q.data_type = "TWSE", 1
    q.bid_prices, q.ask_prices, q.bid_volumes, q.ask_volumes = [10.15], [10.2], [1], [1]
    f.receive(q)
    assert f.sample().last.sequence == 1
    s.elapsed = 3.1
    assert f.sample() is None
    f.event(Row(event_code="disconnected"))
    s.tick()
    with pytest.raises(Blocked):
        f.sample()


@pytest.mark.parametrize(
    "kind",
    [
        "no_id",
        "timeout",
        "wrong_price",
        "partial",
        "foreign",
        "external",
        "wrong_branch",
        "mismatch",
        "duplicate",
        "rejected",
        "fill_lost",
        "terminal_conflict",
        "residual_quantity",
        "lost_ack",
        "no_callback",
    ],
)
def test_receipt_faults_never_cause_a_repeat(db, kind):
    class Faulty(Scenario):
        def create_order(self, **kw):
            t = super().create_order(**kw)
            if kw["action"] == "B":
                if kind == "no_id":
                    t.order.order_id = ""
                if kind == "timeout":
                    raise TimeoutError()
                if kind == "wrong_price":
                    self.orders[0]["Price"] = "10.15"
                if kind == "partial":
                    self.fills[0]["DealQtyN"] = "0.5"
                if kind == "foreign":
                    self.orders.append(dict(self.orders[0], Account="outsider"))
                if kind == "external":
                    self.orders.append(dict(self.orders[0], OrderNo="external"))
                if kind == "wrong_branch":
                    self.orders[0]["BrokerId"] = "foreign"
                if kind == "mismatch":
                    t.operations[0].nid = "unrelated"
                if kind == "duplicate":
                    self.fills.append(self.fills[0].copy())
                if kind == "rejected":
                    t.operations[0].status = "Failed"
                if kind == "lost_ack":
                    self.orders.clear()
                if kind == "terminal_conflict":
                    t.order_status.status = "Failed"
                if kind == "residual_quantity":
                    t.order_status.modified_quantity = 1
            elif kind == "fill_lost":
                self.fills.pop(0)
            return t

    s = Faulty(plan(), "profit")
    a = s.attempt(db)
    if kind == "no_callback":
        s.emit = lambda event: None
    if kind in ("duplicate", "no_callback"):
        a.execute()
        assert a.closed and a.callbacks_complete() == (kind == "duplicate")
    else:
        with pytest.raises((Blocked, TimeoutError)):
            a.execute()
        assert db.outstanding() and not a.closed
    assert [k for k, _ in s.calls].count("B") == 1
    assert [k for k, _ in s.calls].count("S") <= 1
    if kind in ("terminal_conflict", "residual_quantity"):
        assert [k for k, _ in s.calls] == ["B"]


@pytest.mark.parametrize(
    "fault", ["none", "foreign", "missing", "midnight", "conflict", "exposure", "lost_fill"]
)
def test_recovery_reopens_ledger_and_requires_consistent_terminal_proof(
    tmp_path, monkeypatch, fault
):
    class History(Scenario):
        def get_trades(self, full=False):
            return self.trades if full else super().get_trades()

    prior = History(plan(), "profit")
    store = tmp_path / "private"
    with ledger(store, exclusive=True) as db:

        def crash(*args, **kwargs):
            raise OSError("simulated loss before committing final state")

        monkeypatch.setattr(db, "settle", crash)
        with pytest.raises(OSError):
            prior.attempt(db).execute()
    with ledger(store, exclusive=True) as db:
        run, account, spec = db.outstanding()
        history = History(spec, "quiet")
        history.trades = dict(prior.trades)
        history.orders = list(prior.orders)
        history.fills = list(prior.fills)
        if fault == "foreign":
            history._account = "unrelated"
        if fault == "missing":
            history.trades.pop(next(iter(history.trades)))
        if fault == "midnight":
            history.elapsed = 14 * 3600 - 1
        if fault == "conflict":
            next(iter(history.trades.values())).order_status.status = "Cancelled"
        if fault == "exposure":
            history.position = 1000
        if fault == "lost_fill":
            history.fills.pop()
        broker = history.attempt(db).broker
        report = Report(tmp_path, "recover")
        if fault == "none":
            assert account == broker.identity
            recover(report, broker, db, run)
            assert not db.outstanding() and "recovered" in db.entries(run)
        else:
            with pytest.raises(Blocked):
                recover(report, broker, db, run)
            assert db.outstanding() and "recovered" not in db.entries(run)
        assert not history.calls and not db.proofs("offline")


def test_readonly_recovery_after_commit_failure(tmp_path, db, monkeypatch):
    class History(Scenario):
        def get_trades(self, full=False):
            return self.trades if full else super().get_trades()

    s = History(plan(), "profit")
    a = s.attempt(db)

    def crash(**kw):
        raise OSError()

    with monkeypatch.context() as mp:
        mp.setattr(db, "settle", lambda *args, **kw: crash(**kw))
        with pytest.raises(OSError):
            a.execute()
    before = s.calls.copy()
    assert db.outstanding()
    recover(Report(tmp_path, "recover"), a.broker, db, "demo")
    assert before == s.calls and not db.outstanding()
    assert db.totals("test", DAY)["cost"] == 71
    assert not db.proofs("offline")


def test_approval_cancel_no_effect(tmp_path, db, monkeypatch):
    s = Scenario(plan(), "profit")
    b = s.attempt(db).broker
    r = Report(tmp_path, "trade")

    def cancel(r, opts):
        assert opts["stage"] == "confirm" and len(opts["checks"]) == 3
        assert "10.05" in opts["detail"] and "1,000" in opts["detail"]
        raise StopRun()

    b.dt = "Y"
    monkeypatch.setattr(live_session, "prompt", cancel)
    with pytest.raises(StopRun):
        live_session.confirm(r, b, db.totals("test", DAY), "v", b.feed.sample())
    assert not db.outstanding() and not s.calls and not r.manifest["trade_enabled"]


def test_form_never_supplies_credentials_and_production_requires_review(tmp_path, db, monkeypatch):
    p = plan(station="production")
    monkeypatch.setattr(gates, "review_approved", lambda v, plan: False)
    reasons = gates.restrictions(p, db, tmp_path, "v", NOW)
    assert len(reasons) == 1 and "獨立審查" in reasons[0]
    for bad in (dict(account="h"), dict(password="secret"), dict(approve=True)):
        with pytest.raises(ValueError):
            gates.preview(settings(**bad), tmp_path)
    center = AcceptanceCenter(tmp_path)
    with pytest.raises(ValueError):
        center.start({"mode": "trade"})
    monkeypatch.setattr(gates, "desktop_enabled", lambda: False)
    v = center.trade("preview", settings())
    assert not v["token"] and len(v["rehearsal"]) == 4
    with pytest.raises(ValueError):
        center.trade("start", {"token": "anything"})


def test_preview_is_expiring_and_one_shot(tmp_path, db, monkeypatch):
    import contextlib
    import steamer_card_engine.live_journal as journal

    monkeypatch.setattr(gates, "desktop_enabled", lambda: True)
    monkeypatch.setattr(gates, "current_version", lambda: "version")
    monkeypatch.setattr(gates, "ledger", lambda: contextlib.nullcontext(db))
    monkeypatch.setattr(journal, "ledger", lambda: contextlib.nullcontext(db))
    monkeypatch.setattr(gates, "taipei", lambda: NOW)
    import steamer_card_engine.live_plan as plans

    monkeypatch.setattr(plans, "taipei", lambda: NOW)
    center = AcceptanceCenter(tmp_path)
    monkeypatch.setattr(center, "_spawn", lambda *args: args)
    token = center.trade("preview", settings())["token"]
    assert token
    with pytest.raises(ValueError):
        center.trade("start", dict(token=token, approve=True))
    with pytest.raises(ValueError):
        center.trade("start", dict(token=token))
    token = center.trade("preview", settings())["token"]
    center.preview = replace(center.preview, expires=0)
    with pytest.raises(ValueError):
        center.trade("start", dict(token=token))
    token = center.trade("preview", settings())["token"]
    args = center.trade("start", dict(token=token))
    assert args[0] == "trade" and args[1]["plan"] == plan().data()
    with pytest.raises(ValueError):
        center.trade("start", dict(token=token))
