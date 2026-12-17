"""Cross the HTTP, isolated worker and native approval seams without any credentials."""

from contextlib import nullcontext
from datetime import date, datetime, timezone, timedelta
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile
import os
import json
import threading
import time

import pytest

from steamer_card_engine import live_admission as gates, live_session as session
from steamer_card_engine.acceptance_report import Report, read, save, support, StopRun
from steamer_card_engine.acceptance_worker import watch_owner
from steamer_card_engine.live_journal import ledger
from steamer_card_engine.live_plan import Blocked, Plan, canonical, day_preset
from steamer_card_engine.live_rehearsal import Scenario
from test_workshop_v3_api import ORIGIN, app_for, client_for, operator, invoke

DAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 10, 15, tzinfo=timezone(timedelta(hours=8)))


def config(**changes):
    return {
        **dict(
            station="test",
            case="B",
            symbol="1234",
            limit="10.20",
            trigger=None,
            profit=2,
            loss=2,
            hold=20,
            budget=500,
            cash=11000,
            turnover=25000,
            attempts=2,
        ),
        **changes,
    }


def test_operator_json_origin_only_and_no_authority_over_http(tmp_path, monkeypatch):
    monkeypatch.delenv("STEAMER_ACCEPTANCE_DESKTOP", raising=False)
    with client_for(app_for(tmp_path)) as c:
        op = operator(c)
        route = "/acceptance/trade/preview"
        invoke(c, "POST", route, 403, headers=op, json=config())
        op["Origin"] = ORIGIN
        author = {
            "Origin": ORIGIN,
            "Authorization": "Bearer " + (tmp_path / "v3" / "author.token").read_text().strip(),
        }
        invoke(c, "POST", route, 403, headers=author, json=config())
        invoke(
            c,
            "POST",
            route,
            403,
            headers={**op, "Origin": "http://untrusted.invalid"},
            json=config(),
        )
        invoke(c, "POST", route, 403, headers=op, content=b"{}")
        invoke(c, "POST", route, 422, headers=op, json=config(approve=True))
        invoke(c, "POST", "/acceptance/trade/start", 422, headers=op, json={"token": "fake"})
        invoke(c, "POST", "/acceptance/trade/recover", 422, headers=op, json={})
        result = invoke(c, "POST", route, headers=op, json=config(station="production"))
        assert result["estimates"]["reserve"] == 221 and not result["token"]
        assert result["blocked"] and len(result["rehearsal"]) == 4
        assert not invoke(c, "GET", "/acceptance", headers=op)["active"]


def test_pipe_eof_disarms_without_touching_other_workspaces(tmp_path):
    fd, writer = os.pipe()
    try:
        thread = threading.Thread(target=watch_owner, args=(fd, tmp_path))
        thread.start()
        assert not (tmp_path / "stop").exists()
        os.close(writer)
        thread.join(timeout=3)
        assert not thread.is_alive() and (tmp_path / "stop").exists()
    finally:
        os.close(fd)


@pytest.mark.parametrize("branch", ["cancel", "profit"])
def test_parent_exit_during_submitted_order_drains_once_or_retains_holding(tmp_path, branch):
    signal = threading.Event()
    fd, writer = os.pipe()
    thread = threading.Thread(target=watch_owner, args=(fd, tmp_path, signal))
    thread.start()

    def lose_owner(message, state, detail):
        nonlocal writer
        if detail.get("action") == "buy" and "call_ms" in detail:
            os.close(writer)
            writer = None
            assert signal.wait(3)

    try:
        with ledger(tmp_path / "private", exclusive=True) as db:
            s = Scenario(Plan.parse(config(), DAY), branch)
            a = s.attempt(db, stopped=signal.is_set, notify=lose_owner)
            if branch == "cancel":
                a.execute()
                assert [call for call, _ in s.calls] == ["B", "D"] and not db.outstanding()
            else:
                with pytest.raises(Blocked):
                    a.execute()
                assert [call for call, _ in s.calls] == ["B"] and db.outstanding()
    finally:
        if writer is not None:
            os.close(writer)
        thread.join(3)
        os.close(fd)
    assert (tmp_path / "stop").exists() and not thread.is_alive()


def test_sealed_station_history_is_informational_and_version_scoped(tmp_path, monkeypatch):
    monkeypatch.setattr(gates, "review_approved", lambda v, plan: v == "fixture")
    p = Plan.parse(config(station="production"), DAY)
    with ledger(tmp_path / "private") as db:
        assert not gates.qualified(db, "fixture", tmp_path)
        assert not gates.restrictions(p, db, tmp_path, "fixture", NOW)
        for case, branch in (("A", "cancel"), ("B", "profit")):
            spec = Plan.parse(config(case=case, symbol="1234" if case == "A" else "2345"), DAY)
            folder = tmp_path / ("a" if case == "A" else "b")
            folder.mkdir()
            r = Report(folder, "trade")
            r.manifest.update(version="fixture", environment="test", trade_enabled=True)
            s = Scenario(spec, branch)
            a = s.attempt(db, run=folder.name)
            a.version = "fixture"
            a.execute()
            r.reconcile["trade"] = a.status()
            assert session.evidence(r, a)
            r.finish()
            assert read(folder, "result.json")["status"] == "pass"
            db.qualify(folder.name, "fixture", case)
            with ZipFile(BytesIO(support(folder))) as z:
                raw = b" ".join(z.read(f) for f in z.namelist())
                assert all(
                    v not in raw for v in (b"demoB", b"demoS", b"request.json", b"intents.sqlite")
                )
        assert gates.qualified(db, "fixture", tmp_path) == ["A", "B"]
        assert not gates.restrictions(p, db, tmp_path, "fixture", NOW)
        assert gates.restrictions(p, db, tmp_path, "other", NOW)
        assert gates.restrictions(p, db, tmp_path, "fixture", NOW.replace(hour=14))
        (tmp_path / "a" / "events.jsonl").write_bytes(b"changed")
        assert gates.qualified(db, "fixture", tmp_path) == ["B"]
        assert not gates.restrictions(p, db, tmp_path, "fixture", NOW)


def test_review_receipt_requires_exact_independent_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(gates, "BASE", tmp_path)
    monkeypatch.setattr(gates, "ROOT", tmp_path)
    folder = tmp_path / "runs" / "fixture" / "review"
    folder.mkdir(parents=True)
    receipt = tmp_path / "production-review.json"
    receipt.write_text(
        json.dumps(dict(version="fixture", verdict="PASS", primary="PASS", recovery="PASS"))
    )
    assert not gates.review_approved("fixture")

    def put(name, body):
        raw = json.dumps(body).encode()
        (folder / (name + ".json")).write_bytes(raw)
        return {"sha256": sha256(raw).hexdigest()}

    day = DAY + timedelta(days=1)
    profile = Plan.parse(day_preset(day), day)
    candidate = put("candidate", dict(version="fixture", approvalProfile=profile.stamp))
    wave = put(
        "wave",
        dict(
            reviewWaveId="sample",
            candidateManifest=candidate,
            evidenceIndex=put("evidence", {}),
            reviewPlan=put("plan", {}),
            coverageMatrix=put("matrix", {}),
        ),
    )
    primary = put(
        "primary",
        dict(
            actualCandidateVerdict="PASS",
            findingSetStatus="BATCH_COMPLETE",
            binding=dict(reviewWaveId="sample", candidateManifestSha256=candidate["sha256"]),
            reviewer=dict(id="first"),
        ),
    )

    def attach(reviewer="second", verdict="PASS", stamp=profile.stamp):
        audit = put(
            "audit",
            dict(
                binding=dict(reviewWaveId="sample", peerReportSha256=primary["sha256"]),
                auditMode="NARROW",
                recommendation="READY_FOR_SYNTHESIS",
                auditor=dict(id=reviewer),
                unresolvedChallengeIds=[],
            ),
        )
        result = put(
            "synthesis",
            dict(
                reviewWaveId="sample",
                topology="SINGLE_PLUS_NARROW_AUDITOR",
                actualCandidateVerdict=verdict,
                findingSetStatus="AUDITED_BATCH_COMPLETE",
                unresolvedChallengeIds=[],
                laneReports=[primary],
                auditReports=[audit],
            ),
        )
        receipt.write_text(
            json.dumps(
                dict(
                    version="fixture",
                    batch="fixture",
                    profile=stamp,
                    wave=wave["sha256"],
                    synthesis=result["sha256"],
                )
            )
        )

    attach(reviewer="first")
    assert not gates.review_approved("fixture", profile)
    attach(verdict="BLOCKED")
    assert not gates.review_approved("fixture", profile)
    attach(stamp="unrelated")
    assert not gates.review_approved("fixture", profile)
    attach()
    assert gates.review_approved("fixture", profile)
    assert gates.review_approved("fixture", profile.at_ask(profile.limit))
    assert not gates.review_approved("fixture")
    assert not gates.review_approved("different", profile)
    assert not gates.review_approved("fixture", Plan.parse(day_preset(DAY), DAY))
    assert not gates.review_approved(
        "fixture", Plan.parse(config(station="production", symbol="6116"), day)
    )
    for file in folder.glob("*.json"):
        original = file.read_bytes()
        file.write_bytes(original + b" ")
        assert not gates.review_approved("fixture", profile), file
        file.write_bytes(original)


@pytest.mark.skipif(os.name != "nt", reason="Windows desktop integration")
def test_windows_native_selection_and_no_implicit_consent(tmp_path, monkeypatch):
    """Use actual withdrawn Tk controls. No credentials, confirmation, login or SDK."""
    import tkinter as tk
    from tkinter import ttk
    from steamer_card_engine.acceptance_prompt import prompt as native

    real_tk = tk.Tk

    def hidden():
        root = real_tk()
        root.withdraw()
        return root

    monkeypatch.setattr(tk, "Tk", hidden)
    checked = []

    def inspect(window):
        try:
            window.update_idletasks()
            (frame,) = window.winfo_children()
            controls = frame.winfo_children()
            buttons = [w for w in controls if isinstance(w, ttk.Button)]
            assert len(buttons) == 2 and buttons[0].cget("text") == "取消"
            if not checked:
                (choice,) = [w for w in controls if isinstance(w, ttk.Combobox)]
                assert choice.current() == -1 and str(choice.cget("state")) == "readonly"
                assert len(choice["values"]) == 1
            else:
                boxes = [w for w in controls if isinstance(w, ttk.Checkbutton)]
                assert len(boxes) == 3 and all(not w.instate(["selected"]) for w in boxes)
                (code,) = [w for w in controls if isinstance(w, ttk.Entry)]
                assert not code.get() and not window.bind("<Return>")
                assert "實單" in buttons[1].cget("text")
                assert window.winfo_reqwidth() <= window.winfo_screenwidth()
                assert window.winfo_reqheight() <= window.winfo_screenheight()
            buttons[1].invoke()
            assert window.winfo_exists()
            checked.append(True)
            buttons[0].invoke()
        finally:
            try:
                if window.winfo_exists():
                    window.destroy()
            except tk.TclError:
                pass

    monkeypatch.setattr(real_tk, "mainloop", inspect)
    assert (
        native(
            dict(stage="account", title="離線測試", detail="唯一帳戶也要選取", labels=["示例帳戶"]),
            120,
        )
        is None
    )
    with ledger(tmp_path / "db") as db:
        scenario = Scenario(Plan.parse(config(station="production"), DAY), "profit")
        broker = scenario.attempt(db).broker
        broker.dt = broker.validate_product()
        monkeypatch.setattr(session, "prompt", lambda report, options: native(options, 120))
        with pytest.raises(Blocked):
            session.confirm(
                SimpleNamespace(folder=tmp_path),
                broker,
                db.totals("production", DAY),
                "test",
                broker.feed.sample(),
            )
        assert checked == [True, True] and not scenario.calls and not db.outstanding()


@pytest.mark.parametrize("reply", ["cancel", "wrong", "expired", "changed"])
def test_native_approval_not_reusable_or_implicit(tmp_path, monkeypatch, reply):
    with ledger(tmp_path / "private") as db:
        s = Scenario(Plan.parse(config(), DAY), "profit")
        b = s.attempt(db).broker
        b.dt = "Y"
        r = Report(tmp_path, "trade")

        def respond(report, options):
            if reply == "cancel":
                raise StopRun()
            if reply == "changed":
                s.simulation = False
            if reply == "expired":
                monkeypatch.setattr(
                    session, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + 121)
                )
            return dict(
                scope=options["scope"], challenge="no" if reply == "wrong" else options["challenge"]
            )

        monkeypatch.setattr(session, "prompt", respond)
        with pytest.raises((Blocked, StopRun)):
            session.confirm(r, b, db.totals("test", DAY), "v", b.feed.sample())
        assert not r.manifest["trade_enabled"] and not db.outstanding() and not s.calls


def test_production_worker_rechecks_before_prompt(tmp_path, monkeypatch):
    p = Plan.parse(config(station="production"), DAY)
    save(tmp_path, "request.json", dict(plan=p.data(), stamp=p.stamp, version="v"))
    with ledger(tmp_path / "private") as db:
        monkeypatch.setattr(session, "ledger", lambda **kwargs: nullcontext(db))
        monkeypatch.setattr(session, "taipei", lambda: NOW)
        monkeypatch.setattr(session, "desktop_enabled", lambda: True)
        monkeypatch.setattr(session, "current_version", lambda: "v")
        monkeypatch.setattr(session, "prompt", lambda *args: pytest.fail("no credentials"))
        monkeypatch.setattr(gates, "review_approved", lambda v, plan: False)
        with pytest.raises(Blocked, match="獨立審查"):
            session.session(Report(tmp_path, "trade"), None)


@pytest.mark.parametrize(
    "choice",
    [
        "approve",
        "cancel",
        "wrong_station",
        "no_day_trade",
        "existing_position",
        "changed_code",
        "quick_profit",
        "quick_stop",
        "quick_timeout",
        "quick_cancel",
        "quick_over",
        "quick_no_day_trade",
        "quick_missing_review",
        "quick_no_inventory",
        "quick_change_ask",
        "quick_no_sale",
        "quick_repeat",
        "quick_lost_review",
        "quick_book",
        "quick_book_tap",
        "quick_book_old",
        "quick_book_missing",
        "quick_book_stopped",
        "quick_book_changed",
        "quick_book_bad_scope",
        "quick_book_revoked",
        "quick_book_revoked_after_hold",
        "quick_book_revoke_login",
        "quick_book_revoke_account",
        "quick_book_changed_login",
        "quick_book_closed_account",
        "quick_book_revoke_inventory_buy",
        "quick_book_revoke_inventory_sell",
        "quick_book_version_inventory_buy",
        "quick_book_version_inventory_sell",
        "quick_book_revoke_credit_buy",
        "quick_book_revoke_credit_sell",
        "quick_book_credit_buy",
        "quick_book_credit_sell",
        "quick_book_changed_code_buy",
        "quick_book_changed_code_sell",
        "quick_book_revoke_working_buy",
        "quick_book_revoke_working_sell",
        "quick_book_late_credit_buy",
        "quick_book_late_credit_sell",
        "quick_book_closed",
        "quick_book_wait",
        "quick_book_no_print",
    ],
)
def test_native_session_to_sealed_result_no_credentials(tmp_path, monkeypatch, choice):
    from steamer_card_engine.live_rehearsal import _ENUMS
    from steamer_card_engine.live_broker import Broker
    from steamer_card_engine.live_session import session as run_session

    quick = choice.startswith("quick_")
    hold = choice.startswith("quick_book")
    day = DAY + timedelta(days=int(hold))
    p = Plan.parse(day_preset(day) if quick else config(), day)
    version = "b" * 64 if hold else "synthetic"
    permission = tmp_path / gates.SUPERVISED_FILE
    if hold:
        monkeypatch.setattr(gates, "BASE", tmp_path)
        permission.write_text(
            canonical(
                dict(
                    purpose="supervised-preflight-v1",
                    day=str(day),
                    version=version,
                    profile=p.stamp,
                    station="production",
                    symbol="6116",
                    case="B",
                    attempts=1,
                )
            ),
            encoding="ascii",
        )
    folder = tmp_path / "round"
    folder.mkdir()
    save(folder, "request.json", dict(plan=p.data(), stamp=p.stamp, version=version))
    r = Report(folder, "trade")
    screens = []

    def phase():
        entries = db.entries(folder.name)
        return "sell" if "sell" in entries else "buy" if "buy" in entries else "preflight"

    class LocalApi(Scenario):
        logged_in = False
        selected = False
        changed_version = False
        logged_out = False

        def tick(self):
            if choice == "quick_book_no_print" or (
                choice == "quick_book_wait" and self.elapsed < 58
            ):
                return
            super().tick()

        def show_account(self):
            return [dict(account_flag="證券", account=self._account, broker_id=self._broker_id)]

        def set_Account(self, value):
            assert value == self._account
            self.selected = True

        def contract(self, kind):
            assert kind == "dic"
            return {
                p.symbol: SimpleNamespace(
                    symbol=p.symbol,
                    market="tse",
                    ref_price=11.05 if quick else 10.0,
                    bear_limit=9.95 if quick else 9.0,
                    bull_limit=12.15 if quick else 11.0,
                    day_trade="No"
                    if choice in {"no_day_trade", "quick_no_day_trade"}
                    else "OnlyBuy",
                )
            }

        def logout(self):
            self.logged_out = True

        def get_trades(self):
            rows = super().get_trades()
            leg = phase()
            if choice == f"quick_book_revoke_working_{leg}":
                permission.write_bytes(b"{}")
            if choice == f"quick_book_late_credit_{leg}":
                self._Credit.append(dict(self._Credit[0], DTCode="N"))
            return rows

        def TSECreditInfo(self, symbol):
            rows = super().TSECreditInfo(symbol)
            leg = phase()
            if choice == "quick_no_sale" or choice == f"quick_book_credit_{leg}":
                rows[0]["DTCode"] = "N"
            if choice == f"quick_book_changed_code_{leg}":
                rows[0]["DTCode"] = "X"
            if choice == f"quick_book_revoke_credit_{leg}":
                permission.write_bytes(b"{}")
            return rows

        def InventorySum(self, unit):
            if choice == "quick_no_inventory":
                return None
            rows = super().InventorySum(unit)
            leg = phase()
            if choice == f"quick_book_revoke_inventory_{leg}":
                permission.write_bytes(b"{}")
            if choice == f"quick_book_version_inventory_{leg}":
                self.changed_version = True
            return rows

    if quick:
        quoted = Plan.parse(
            config(
                station="production",
                symbol=p.symbol,
                limit="11.35" if choice == "quick_over" else "11.05",
            ),
            day,
        )
    else:
        quoted = p
    api = LocalApi(
        quoted,
        "book"
        if hold
        else {"quick_stop": "stop", "quick_timeout": "timeout"}.get(choice, "profit"),
    )
    api._account, api._broker_id = "opaque-local-account", "private-branch"
    if choice == "existing_position":
        api.position = 1000
    if choice == "wrong_station":
        api.simulation = False

    def subscribe(symbol, odd):
        assert symbol == p.symbol and not odd
        api.feed.stream_idle = lambda: True
        api.tick()

    api.SWQuote = SimpleNamespace(
        set_event=lambda cb: None,
        set_cb=lambda cb: setattr(api, "feed", cb.__self__),
        subscribe=subscribe,
        get_subscriptions=lambda: ["TWSE." + p.symbol],
    )

    class LocalBroker(Broker):
        def __init__(self, *args):
            super().__init__(*args, clock=api)

        def market_channel(self):
            return self.api.SWQuote

    def fake_prompt(report, options):
        screens.append(options["stage"])
        assert not api.calls
        if choice == "quick_book_revoke_" + options["stage"]:
            permission.write_bytes(b"{}")
        if choice == "quick_book_changed_login" and options["stage"] == "login":
            api.changed_version = True
        if options["stage"] == "login":
            return ["synthetic-user", "private-placeholder"]
        if options["stage"] == "account":
            assert api._account in options["labels"][0]
            return 0
        assert options["stage"] == "confirm" and options["production"] is quick
        if quick:
            assert "6116" in options["detail"] and "限價 11.05" in options["detail"]
            assert "停利 11.15" in options["detail"] and "停損 10.95" in options["detail"]
            assert "10.90" in options["detail"] and "500" in options["detail"]
        if choice in {"cancel", "quick_cancel"}:
            raise StopRun()
        if hold:
            assert options["hold_symbol"] == "6116" and "有效整張買一" in options["detail"]
            if choice == "quick_book_wait":
                assert 58 <= api.elapsed < 59
            assert len(options["checks"]) == 3 and len(options["challenge"]) == 48
            api.sleep(
                0.2 if choice == "quick_book_tap" else 120 if choice == "quick_book_old" else 1.25
            )
            if choice == "quick_book_stopped":
                (folder / "stop").touch()
            if choice == "quick_book_revoked_after_hold":
                permission.write_bytes(b"{}")
            return {
                "scope": "wrong" if choice == "quick_book_bad_scope" else options["scope"],
                "challenge": "changed" if choice == "quick_book_changed" else options["challenge"],
                **({} if choice == "quick_book_missing" else {"gesture": "hold"}),
            }
        return {"scope": options["scope"], "challenge": options["challenge"]}

    def fake_login(**kwargs):
        assert kwargs["simulation"] is (not quick)
        api.logged_in = True
        return api

    sdk = SimpleNamespace(**vars(_ENUMS), login=fake_login)
    with ledger(tmp_path / "private") as db:
        monkeypatch.setattr(session, "ledger", lambda **kwargs: nullcontext(db))
        monkeypatch.setattr(
            session,
            "taipei",
            lambda: (
                api.now().replace(hour=14)
                if (choice == "quick_book_closed" and "confirm" in screens)
                or (choice == "quick_book_closed_account" and "account" in screens)
                else api.now()
            ),
        )
        if hold:
            monkeypatch.setattr(
                session, "time", SimpleNamespace(monotonic=api.mono, sleep=api.sleep)
            )
        monkeypatch.setattr(session, "desktop_enabled", lambda: True)

        def running_version():
            if choice == "quick_book_revoked" and "buy" in db.entries(folder.name):
                permission.write_bytes(b"{}")
            if api.changed_version:
                return "changed"
            return "changed" if choice == "changed_code" and "confirm" in screens else version

        monkeypatch.setattr(session, "current_version", running_version)
        monkeypatch.setattr(session, "prompt", fake_prompt)
        monkeypatch.setattr(session, "Broker", LocalBroker)

        def review(ver, plan):
            assert ver == "synthetic"
            if choice == "quick_missing_review" and "confirm" in screens:
                return False
            if choice == "quick_lost_review" and "buy" in db.entries(folder.name):
                return False
            return True

        if not hold:
            monkeypatch.setattr(gates, "review_approved", review)
        if quick:
            monkeypatch.setattr(
                gates, "qualified", lambda *a: pytest.fail("must not require test credentials")
            )
        if choice == "quick_change_ask":
            original = session.rehearse

            def slipped(plan):
                result = original(plan)
                if not plan.preset:
                    api.plan = Plan.parse(
                        config(station="production", symbol=p.symbol, limit="11.10"), DAY
                    )
                    api.tick()
                return result

            monkeypatch.setattr(session, "rehearse", slipped)
        if choice in {
            "approve",
            "quick_profit",
            "quick_stop",
            "quick_timeout",
            "quick_repeat",
            "quick_book",
            "quick_book_wait",
        }:
            assert run_session(r, sdk) == (None if quick else ("synthetic", "B"))
            assert screens == ["login", "account", "confirm"]
            assert [x for x, _ in api.calls] == ["B", "S"] and not api.position
            r.finish()
            result = read(folder, "result.json")
            assert result["status"] == "pass" and result["trade"]["safe"]
            assert result["trade_enabled"] and result["environment"] == p.station
            if quick:
                assert result["trade"]["winner"] == {
                    "quick_stop": "stop",
                    "quick_timeout": "timeout",
                    "quick_book": "timeout",
                    "quick_book_wait": "timeout",
                }.get(choice, "profit")
                assert result["trade"]["timedBook"] is hold
                assert r.manifest["limits"]["limit"] == "11.05"
                assert not db.proofs("synthetic")
                assert api.trades["demoB6116"].order.price == 11.05
                assert api.trades["demoS6116"].order.price == (
                    10.90
                    if choice in {"quick_stop", "quick_timeout", "quick_book", "quick_book_wait"}
                    else 11.15
                )
                assert db.totals("production", day)["cost"] < 1000
                if choice == "quick_repeat":
                    another = tmp_path / "another"
                    another.mkdir()
                    save(
                        another,
                        "request.json",
                        dict(plan=p.data(), stamp=p.stamp, version="synthetic"),
                    )
                    with pytest.raises(Blocked, match="次數"):
                        run_session(Report(another, "trade"), sdk)
                    assert screens == ["login", "account", "confirm"]
            assert {"C07.orders", "C07.events", "C07.fills", "D02.scope"} <= {
                x["id"] for x in result["checks"] if x["status"] == "pass"
            }
            with ZipFile(BytesIO(support(folder))) as z:
                raw = b" ".join(z.read(f) for f in z.namelist())
                assert all(
                    secret not in raw
                    for secret in (
                        b"opaque-local-account",
                        b"private-branch",
                        b"private-placeholder",
                        b"synthetic-user",
                        b"demoB1234",
                        b"demoS1234",
                        b"demoB6116",
                        b"demoS6116",
                    )
                )
        else:
            with pytest.raises((StopRun, Blocked)):
                run_session(r, sdk)
            if choice in {"quick_book_revoke_login", "quick_book_changed_login"}:
                assert screens == ["login"] and not api.logged_in and not api.logged_out
                assert not api.calls and not db.outstanding()
                return
            if choice in {"quick_book_revoke_account", "quick_book_closed_account"}:
                assert screens == ["login", "account"] and api.logged_in and not api.selected
            if hold and choice.endswith(("_buy", "_sell")):
                leg = choice.rsplit("_", 1)[1]
                assert api.logged_out and r.manifest["trade_enabled"]
                assert leg + ".not_called" in db.entries(folder.name)
                if leg == "sell":
                    assert [call for call, _ in api.calls] == ["B"] and api.position == 1000
                    assert db.outstanding()[2] == p.at_ask(quoted.limit)
                    assert not r.reconcile["trade"]["safe"]
                else:
                    assert not api.calls and not api.position and not db.outstanding()
                    assert db.totals("production", day)["cost"] == 0
                return
            assert not api.calls
            if choice == "quick_book_no_print":
                assert 65 <= api.elapsed < 66 and screens == ["login", "account"]
            if choice in {"quick_lost_review", "quick_book_revoked"}:
                assert "buy.not_called" in db.entries(folder.name)
                assert db.totals("production", day)["cost"] == 0
            else:
                assert not r.manifest["trade_enabled"]
        assert api.logged_out and not db.outstanding()


def test_loss_of_owner_disarms_even_without_writable_marker(tmp_path):
    stop = threading.Event()
    fd, writer = os.pipe()
    os.close(writer)
    try:
        watch_owner(fd, tmp_path / "absent", stop)
    finally:
        os.close(fd)
    report = Report(tmp_path, "trade", stop)
    with pytest.raises(StopRun):
        report.guard()


def test_stop_between_reservation_and_dispatch_is_proven_unsent(tmp_path, monkeypatch):
    with ledger(tmp_path) as db:
        s = Scenario(Plan.parse(config(), DAY), "profit")
        veto = threading.Event()
        a = s.attempt(db, stopped=veto.is_set)
        original = db.begin

        def begin(*args):
            original(*args)
            veto.set()

        monkeypatch.setattr(db, "begin", begin)
        with pytest.raises(Blocked):
            a.execute()
        assert not s.calls and not db.outstanding()
        assert "buy.not_called" in db.entries("demo")
        assert db.totals("test", DAY) == dict(attempts=0, cost=0, turnover=0)
        assert a.status()["safe"] and a.status()["actions"] == []


@pytest.mark.parametrize("action", ["change", "cancel_buy", "cancel_sell"])
def test_fill_beats_amendment_after_durable_intent(tmp_path, monkeypatch, action):
    with ledger(tmp_path) as db:
        case = "A" if action == "change" else "B"
        scenario = Scenario(
            Plan.parse(config(case=case), DAY), "residual" if action == "cancel_sell" else "cancel"
        )
        attempt = scenario.attempt(db)
        original = db.intent

        def commit(run, operation, **body):
            original(run, operation, **body)
            if operation == action:
                (trade,) = scenario.get_trades().values()
                scenario._event(trade, "F", trade.order_status.modified_price)
                scenario.branch = "profit"
                scenario.tick()

        monkeypatch.setattr(db, "intent", commit)
        attempt.execute()
        assert [call for call, _ in scenario.calls] == ["B", "S"]
        assert action + ".not_called" in db.entries("demo")
        assert "flat" in db.entries("demo") and not db.outstanding()
        assert not scenario.position and attempt.closed


@pytest.mark.parametrize("fault", ["inventory", "expiry", "version", "position"])
def test_late_veto_after_saving_intent_blocks_effect(tmp_path, monkeypatch, fault):
    with ledger(tmp_path) as db:
        scenario = Scenario(Plan.parse(config(), DAY), "profit")
        attempt = scenario.attempt(db)
        original = db.intent

        def commit(run, operation, **body):
            original(run, operation, **body)
            if operation == "sell":
                if fault == "expiry":
                    scenario.elapsed += 4
                if fault == "position":
                    scenario.position = 0

        monkeypatch.setattr(db, "intent", commit)

        def validate():
            if fault == "inventory":
                scenario.position = 1000
            if fault == "version" and "buy" in db.entries("demo"):
                raise Blocked("changed")

        attempt.validate_new = validate
        with pytest.raises(Blocked):
            attempt.execute()
        never_bought = fault in {"inventory", "version"}
        assert [call for call, _ in scenario.calls] == ([] if never_bought else ["B"])
        assert bool(db.outstanding()) is not never_bought
        assert ("buy.not_called" if never_bought else "sell.not_called") in db.entries("demo")


def test_stop_between_change_intent_and_dispatch_only_cancels_owned_buy(tmp_path, monkeypatch):
    with ledger(tmp_path) as db:
        scenario = Scenario(Plan.parse(config(case="A"), DAY), "cancel")
        stop = threading.Event()
        attempt = scenario.attempt(db, stopped=stop.is_set)
        original = db.intent

        def commit(run, operation, **body):
            original(run, operation, **body)
            if operation == "change":
                stop.set()

        monkeypatch.setattr(db, "intent", commit)
        attempt.execute()
        assert [call for call, _ in scenario.calls] == ["B", "D"]
        assert "change.not_called" in db.entries("demo")
        assert attempt.closed and not db.outstanding()
