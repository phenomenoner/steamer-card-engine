"""Discriminate observed quote delivery, hypothetical fills and broker evidence."""

from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal as D
import json
import sqlite3
from types import SimpleNamespace as Row

import pytest

from steamer_card_engine.live_journal import Journal
from steamer_card_engine.live_plan import Plan, TZ, day_preset
from tools.market_replay import RecordedScenario, reference, replay
from tools.market_tape import FileSlice, MarketEvent, NANO, Tape, TradeActivity, clock_time

START = datetime(2026, 12, 10, 10, tzinfo=TZ)
DAY = START.date()
ORIGIN = 100 * NANO


def market_row(t, price=None, bid=11.0, ask=11.05, *, age=0, trial=False):
    stamp = START + timedelta(seconds=t)
    quote = Row(
        symbol="6116",
        exchange="TWSE",
        data_type=1 if price is None else 2,
        simtrade=int(trial),
        datetime=clock_time(stamp - timedelta(seconds=age)),
        bid_prices=[bid],
        ask_prices=[ask],
        bid_volumes=[1],
        ask_volumes=[1],
        close=price or 11.00,
        volume=1,
    )
    ns = ORIGIN + round(t * NANO)
    return MarketEvent(round(t * 1000), stamp, ns, ns - 100_000, quote.datetime, quote)


BASE = [market_row(0.1), market_row(0.11, 11.05), market_row(5), market_row(5.1, 11.05)]
BUY = BASE + [market_row(5.35, 11.05)]


def window(rows, mode):
    p = Plan.parse(day_preset(DAY), DAY)
    s = RecordedScenario(p, mode, rows, START, ORIGIN)
    with closing(sqlite3.connect(":memory:")) as db:
        return s.run_window(Journal(db), D("9.95"), D("12.15"))


@pytest.mark.parametrize("mode", ["book", "print"])
@pytest.mark.parametrize(
    "branch,bid,when", [("profit", 11.15, 7.2), ("stop", 10.95, 7.2), ("timeout", 11.0, 35.5)]
)
def test_replays_real_attempt_in_memory(mode, branch, bid, when):
    rows = BUY + [
        market_row(when, bid=bid, ask=round(bid + 0.05, 2)),
        market_row(when + 0.1, bid),
        market_row(when + 0.5, bid),
    ]
    r = window(rows, mode)
    assert r["state"] == "flat" and r["winner"] == branch and r["held"] == 0
    assert [f["price"] for f in r["fills"]] == ["11.05", f"{bid:.2f}"]
    assert r["actions"] == ["B", "S"]


def test_trade_silence_is_not_a_sell_and_crossing_is_not_a_fill():
    for model in ("book", "print"):
        r = window(BUY + [market_row(35), market_row(36)], model)
        assert r["state"] == "timeout_gap" and r["held"] == 1000
        assert r["actions"] == ["B"] and r["winner"] is None
    assert window(BASE, "print")["state"] == "no_fill"
    assert window(BASE, "print")["actions"] == ["B", "D"]
    path = BUY + [market_row(7, bid=11.15, ask=11.20), market_row(7.1, 11.15)]
    assert window(path, "book")["state"] == "flat"
    sell = window(path, "print")
    assert sell["winner"] == "profit" and sell["state"] == "no_sell" and sell["held"] == 1000
    assert sell["actions"] == ["B", "S", "D"]


def test_dated_book_timer_separates_sell_intent_from_a_later_fill(tmp_path):
    from dataclasses import replace

    t = save(tmp_path, *recording())
    shift = timedelta(days=1)
    t.day = DAY + shift
    t.start = START + shift - timedelta(seconds=60)
    t.first_stats["mono_ns"] = ORIGIN - 60 * NANO
    t.last_stats["mono_ns"] = ORIGIN + 180 * NANO

    def run(extra):
        t.target = [replace(r, wall=r.wall + shift) for r in BUY + extra]
        result = replay(t, {"low": "9.95", "high": "12.15"})
        assert len(result["variations"]) == 4
        return result["windows"]

    book, later = run([market_row(37)])
    assert book["timedBook"] and book["state"] == "flat" and book["actions"] == ["B", "S"]
    assert (
        later["timedBook"] and later["state"] == "no_sell" and later["actions"] == ["B", "S", "D"]
    )
    assert later["held"] == 1000 and len(later["fills"]) == 1
    _, later = run([market_row(37), market_row(39, 11.0)])
    assert later["state"] == "flat" and later["winner"] == "timeout" and later["timedBook"]
    for row in run([market_row(34)]):
        assert not row["timedBook"] and row["actions"] == ["B"] and row["held"] == 1000


def test_entry_filters_and_trial_consumption():
    assert window([market_row(1), market_row(2, 11, trial=True)], "book")["state"] == "no_quote"
    assert (
        window([market_row(1, bid=11.3, ask=11.35), market_row(2, 11.30)], "book")["state"]
        == "price"
    )
    assert window(BASE[:2], "book")["state"] == "no_entry"
    # Received after the order but the trade itself preceded it.
    assert window(BASE + [market_row(5.8, 11.0, age=0.7)], "print")["state"] == "no_fill"
    assert window(BASE + [market_row(5.8, 11.0, trial=True)], "print")["state"] == "no_fill"
    assert window(BASE + [market_row(15.3, 11.0)], "print")["state"] == "no_fill"
    assert window(BASE + [market_row(5.8, 11.1)], "print")["state"] == "no_fill"


def write(path, items):
    path.write_text("".join(json.dumps(item) + "\n" for item in items), encoding="utf-8")


def recording():
    rows = [market_row(0.1), market_row(0.2, 11), market_row(0.3), market_row(0.4, 11)]
    quotes = []
    native = []
    for i, r in enumerate(rows, 1):
        q = vars(r.quote).copy()
        if i >= 3:
            q["symbol"] = "2330"
        common = dict(
            schema=1,
            generation=1,
            mode="live",
            odd_lot=False,
            capture_seq=i,
            recv_wall_ns=int(START.timestamp()) * NANO + r.mono - ORIGIN,
        )
        quotes.append(dict(common, raw=q, source="SWQuote", recv_mono_ns=r.mono))
        raw = dict(
            symbol=q["symbol"],
            exchange="TWSE",
            kind=13 if q["data_type"] == 1 else 2,
            envelope=r.stamp,
            match="" if i % 2 else r.stamp,
            price=q["close"],
            qty=1,
            simtrade=0,
            entered_ns=r.entered,
            decoded_ns=r.entered + 10,
            pending=0,
            capacity=10000,
            unsure=False,
        )
        native.append(dict(common, raw=raw, source="Ingress", recv_mono_ns=r.mono - 100))
    events = [
        dict(
            kind="start",
            mode="production-readonly",
            trade_enabled=False,
            day=DAY.isoformat(),
            symbols=["6116", "2330"],
        ),
        dict(kind="online", sdk="2.1.4"),
        dict(kind="subscribed", symbols=["6116", "2330"], ticks=["6116", "2330"]),
    ]
    pair = dict(kind="event", channel="raw", code="SUBSCRIBE_OK", status="SW000")
    all_written = dict(offered=4, written=4, queued=0)
    metrics = dict(
        uncertain=False,
        disk_error=False,
        lost_events=False,
        disconnected=False,
        ingress_errors=0,
        raw=all_written.copy(),
        native=all_written.copy(),
        tick={"queued": 0},
    )
    events.extend(
        [
            pair.copy(),
            pair.copy(),
            dict(
                kind="event",
                channel="value",
                code="SUBSCRIBE_FAIL",
                status="QUOTE_SERVER_NO_PERMISSION_SUBSCRIPTION",
            ),
            dict(kind="stats", **metrics),
            dict(pair, code="UNSUBSCRIBE_OK", seq_ns=ORIGIN + 6 * NANO),
            dict(pair, code="DISCONNECTED", status="SW001", seq_ns=ORIGIN + 7 * NANO),
            dict(metrics, kind="capture_end", disconnected=True, writer_alive=False),
            dict(kind="ended", reason="stopped", logout=True),
        ]
    )
    for i, row in enumerate(events):
        row.update(
            mono_ns=ORIGIN + i * NANO,
            at=(START + timedelta(seconds=i)).isoformat(),
            wall_ns=int(START.timestamp() + i) * NANO,
        )
    return events, quotes, native


def save(p, events, quotes, native):
    write(p / "events.jsonl", events)
    write(p / "quotes-2026-12-10-g0001.jsonl", quotes)
    write(p / "ingress-2026-12-10-g0001.jsonl", native)
    return Tape(p)


def test_orderly_disconnect_and_distinct_optional_channel(tmp_path):
    t = save(tmp_path, *recording())
    assert not t.errors and t.logout and t.ended
    assert len(t.target) == 2 and t.by_symbol["6116"]["trade"] == 1
    assert t.value_errors["QUOTE_SERVER_NO_PERMISSION_SUBSCRIPTION"] == 1 and not t.value
    assert t.summary()["rawShutdown"] == ["UNSUBSCRIBE_OK", "DISCONNECTED"]
    assert replay(t, {}) == dict(skip="bounds")
    t.day += timedelta(days=1)
    assert replay(t, {}) == dict(skip="bounds")
    t.day += timedelta(days=1)
    assert replay(t, {}) == dict(skip="date")


@pytest.mark.parametrize(
    "change",
    [
        "order",
        "stamp",
        "source",
        "skip",
        "trial",
        "scale",
        "sequence",
        "latency",
        "queue",
        "writer",
        "drop",
        "disconnect",
        "earlier",
        "unknown",
        "logout",
        "duplicate",
    ],
)
def test_bad_evidence_cannot_seed_replay(tmp_path, change):
    ev, q, n = recording()
    match = n[1]["raw"]
    if change == "order":
        n.reverse()
    elif change == "stamp":
        match["match"] = ""
    elif change == "source":
        q[0]["generation"] = 2
    elif change == "skip":
        q.pop()
    elif change == "trial":
        match["simtrade"] = 1
    elif change == "scale":
        match["qty"] = 1000
    elif change == "sequence":
        q[2]["capture_seq"] = 2
    elif change == "latency":
        match["entered_ns"] = q[1]["recv_mono_ns"] + 1
    elif change == "queue":
        match["pending"] = 10000
    elif change == "writer":
        ev[-2]["writer_alive"] = True
    elif change == "drop":
        ev[-2]["raw"]["dropped"] = 1
    elif change == "disconnect":
        ev[-5]["disconnected"] = True
    elif change == "earlier":
        ev.insert(6, ev.pop(-3))
    elif change == "unknown":
        ev.pop(-4)
    elif change == "logout":
        ev[-1]["logout"] = False
    elif change == "duplicate":
        ev.append(ev[-1])
    t = save(tmp_path, ev, q, n)
    assert t.errors and replay(t, dict(low="9.95", high="12.15")) == dict(skip="quality")


def test_closed_truncation_and_open_prefix(tmp_path):
    save(tmp_path, *recording())
    p = tmp_path / "quotes-2026-12-10-g0001.jsonl"
    first = FileSlice(p)
    with p.open("ab") as f:
        f.write(b'{"raw":')
    assert len(list(first.read())) == 4 and first.summary()["partialBytes"] == 0
    t = Tape(tmp_path)
    assert t.errors["damaged"] and t.summary()["files"][p.name]["partialBytes"] == 7


def test_common_trade_slots_exclude_edges_and_do_not_carry_delayed_quotes_forward():
    grid = TradeActivity()
    assert grid.summary() is None

    def add(code, when, delivered):
        grid.add(code, START + timedelta(seconds=when), START + timedelta(seconds=delivered))

    add("6116", 0, 0)
    add("6116", 1, 1.1)
    add("2330", 0, 0.01)
    assert grid.summary() is None
    add("6116", 3, 3)
    add("6116", 5.999999, 6)
    add("6116", 6.5, 9)
    add("2330", 6, 6)
    add("2330", 7, 7.1)
    add("6116", 12.2, 12.3)
    add("2330", 16, 16.2)
    result = grid.summary()
    assert result["start"] == "10:00:03.000" and result["end"] == "10:00:12.000"
    assert result["count"] == result["seconds"] == 3
    assert result["symbols"]["6116"] == dict(states="210", withTrade=2, sameSlot=1)
    assert result["symbols"]["2330"] == dict(states="020", withTrade=1, sameSlot=1)


def test_public_clock_not_substituted_for_feed(tmp_path):
    q = dict(
        c="6116",
        n="彩晶",
        d="20261210",
        t="10:00:00",
        ex="tse",
        tlong=str(int(START.timestamp() * 1000)),
        v="100",
        b="11.0000_",
        a="11.0500_",
        g="5_",
        f="1_",
        w="9.95",
        y="11.05",
        u="12.15",
    )
    stamp = (START + timedelta(seconds=90)).isoformat()
    row = dict(quote=q, peers=[], received=stamp)
    p = tmp_path / "twse-market.jsonl"
    write(p, [row, row, dict(row, quote=dict(q, d="20261209")), dict(error="Timeout")])
    info = reference(tmp_path, DAY)
    assert info["valid"] == 2 and info["distinct"] == 1 and info["lag_s"]["p50"] == 90
    assert info["peers"]["6116"]["unique"] == 1 and info["peers"]["6116"]["tight"] == 1
    assert info["low"] == "9.95" and info["high"] == "12.15"
    write(p, [row, dict(row, quote=dict(q, u="12.10"))])
    info = reference(tmp_path, DAY)
    assert info["conflict"] and "low" not in info


def test_report_is_offline_binds_inputs_and_rejects_digest_mismatch(tmp_path):
    from hashlib import sha256
    from tools.analyze_market_observation import generate, latest

    session = tmp_path / "live-acceptance-20261210" / "intraday" / "superpy-100000-9fe1a0eb"
    session.mkdir(parents=True)
    tape = save(session, *recording())
    assert latest(tmp_path) == session
    write(session.parent / "twse-6116.jsonl", [dict(error="network")])
    context = dict(
        day=str(DAY),
        session=session.name,
        hashes={
            name: dict(sha256=v.summary()["sha256"], size=v.size) for name, v in tape.files.items()
        },
    )
    proof = session.parent / ("context-" + session.name + ".json")
    proof.write_text(json.dumps(context))
    html, report = generate(session)
    assert html.exists() and report["trade_enabled"] is False and report["mode"] == "offline"
    assert not report["recording"]["issues"] and report["replay"]["skip"] == "bounds"
    assert report["context"]["sha256"] == sha256(proof.read_bytes()).hexdigest()
    assert "__OBSERVATION_JSON__" not in html.read_text("utf8")
    hashes = [key for key in context["hashes"] if key.startswith("quotes-")]
    context["hashes"][hashes[0]]["sha256"] = "0" * 64
    proof.write_text(json.dumps(context))
    html, report = generate(session)
    assert report["recording"]["issues"]["digest"] == 1 and report["replay"]["skip"] == "quality"
    assert json.loads((html.parent / "summary.json").read_bytes()) == report


def test_report_never_turns_an_unverified_notification_into_html(tmp_path):
    from tools.analyze_market_observation import generate

    folder = tmp_path / "superpy-100000-9fe1a0eb"
    folder.mkdir()
    events, q, n = recording()
    payload = "</script><img src=x onerror=alert(1)>"
    events[0]["at"] = payload
    events[2]["private"] = "never-include"
    save(folder, events, q, n)
    html, report = generate(folder)
    rendered = html.read_text("utf8")
    assert payload not in rendered and "never-include" not in rendered
    assert "default-src 'none'" in rendered


def test_optin_value_failure_does_not_erase_good_raw_but_raw_fault_blocks(tmp_path):
    ev, q, n = recording()
    ev[0].update(minutes=15, include_value=False)
    ev[-1]["reason"] = "duration"
    ev.pop(5)
    t = save(tmp_path, ev, q, n)
    assert not t.errors and not t.value_requested
    ev[-2]["interrupted_before_stop"] = True
    t = save(tmp_path, ev, q, n)
    assert t.errors["raw_interrupted"]


def test_later_print_explanation_is_observational():
    from tools.market_replay import explain_wait

    path = BUY + [market_row(35), market_row(36), market_row(40, 11.05)]
    view = window(path, "print")
    original = view.copy()
    explain_wait(view, path, DAY)
    assert view["state"] == original["state"] == "timeout_gap"
    assert view["nextTrade"] == "10:00:40.000" and view["waitSeconds"] == 4.65
    assert view["held"] == 1000 and view["actions"] == ["B"]


def test_replay_gate_requires_joint_age_and_a_complete_window(tmp_path):
    from dataclasses import replace
    from tools.analyze_market_observation import freshness
    from tools.market_replay import replay

    t = save(tmp_path, *recording())
    t.target = BUY + [market_row(15)]
    t.start = START - timedelta(seconds=60)
    t.first_stats["mono_ns"] = ORIGIN - 60 * NANO
    t.last_stats["mono_ns"] = ORIGIN + 179 * NANO
    bounds = {"low": "9.95", "high": "12.15"}
    assert not replay(t, bounds)["windows"]
    t.last_stats["mono_ns"] = ORIGIN + 180 * NANO
    r = replay(t, bounds)
    assert len(r["windows"]) == 2
    assert [(v["ticks"], v["hold"], v["reserve"]) for v in r["variations"]] == [
        (2, 30, 224),
        (3, 30, 274),
        (2, 60, 224),
        (3, 60, 274),
    ]
    assert r["variations"][0]["models"] == r["models"]
    for v in r["variations"]:
        assert [x["start"] for x in v["outcomes"]] == [x["start"] for x in r["windows"]]
        assert [x["model"] for x in v["outcomes"]] == ["book", "print"]
    assert day_preset(DAY)["hold"] == 30 and day_preset(DAY)["profit"] == 2
    assert r["windows"][0]["start"] == r["windows"][1]["start"] == "10:00:00.000"
    f = freshness(t, bounds)
    assert f["seconds"] == 15
    # At second 8, the book delivered at 5.000 actually entered at 4.999900.
    # Its age exceeds three seconds even though the public callback fits.
    assert f["recent"] == f["tight"] == f["within"] == 5
    t.target[2] = replace(t.target[2], entered=t.target[2].mono)
    assert freshness(t, bounds)["within"] == 6


def test_comparisons_use_whole_responses_never_bridge_missing_boundaries():
    from tools.market_replay import _joint_intervals

    a = START

    def make(sec, quantity, skew=1):
        return {
            "6116": (a + timedelta(seconds=sec), quantity),
            "2330": (a + timedelta(seconds=sec + skew), 2 * quantity),
        }

    points = [
        make(-30, 100),
        make(0, 102),
        make(0, 102),  # closest time, duplicate ignored
        make(300, 115),
        make(315, 117),  # last observation is not necessarily closest
        {"6116": (a + timedelta(seconds=600), 120)},  # no 2330
        make(900, 130),
        make(1200, 129),  # falling cumulative quantity
        make(1500, 140, skew=189),  # symbols in different time bins
    ]
    valid = list(_joint_intervals(points, {"6116", "2330"}))
    assert len(valid) == 1
    first, last, x, y = valid[0]
    assert first == a and last == a + timedelta(minutes=5)
    assert x["6116"][1] == 102 and y["6116"][1] == 115


def test_joint_boundaries_keep_the_measured_duration(tmp_path):
    def public_row(s, v, skew):
        def build(code, when, vol):
            return dict(
                c=code,
                n="sample",
                d="20261210",
                ex="tse",
                t=when.strftime("%H:%M:%S"),
                tlong=str(int(when.timestamp() * 1000)),
                v=str(vol),
                b="11.0000_",
                a="11.0500_",
                g="5_",
                f="1_",
                w="9.95",
                y="11.05",
                u="12.15",
            )

        t = START + timedelta(seconds=s)
        return dict(
            quote=build("6116", t, v),
            peers=[build("2330", t + timedelta(seconds=skew), v)],
            received=(t + timedelta(seconds=90)).isoformat(),
        )

    write(
        tmp_path / "twse-market.jsonl",
        [public_row(0, 10, 60), public_row(300, 30, 0), public_row(300, 30, 0)],
    )
    info = reference(tmp_path, DAY)
    assert len(info["common"]) == 1
    for code, rate in [("6116", 4), ("2330", 5)]:
        row = info["peers"][code]
        assert row["growing"] == row["intervals"] == 1 and row["unique"] == 2
        assert row["delta"] == 20 and row["medianPerMinute"] == rate
