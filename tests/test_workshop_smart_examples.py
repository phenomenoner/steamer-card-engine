"""Operator and author contracts for the historical TW-C examples, entirely local."""

import json
from dataclasses import replace
from copy import deepcopy

import pytest

from steamer_card_engine import smart_catalog
from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.smart_replay import A, B, C, DAYS, dataset
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA, builtin_decks, compile_batch
from steamer_card_engine.workshop_v3_runtime import advance_simulation, new_simulation

DECKS = {d["id"]: d for d in builtin_decks() if d["id"].startswith("tw-c")}


def batch(*numbers, data=None, overrides=None, source=None):
    data = data or dataset()
    instances = [
        dict(id=f"item{i}", deck_id=f"tw-c{n:02}", deck_version=1, overrides=overrides or {})
        for i, n in enumerate(numbers)
    ]
    profile = dict(
        schema=PROFILE_SCHEMA,
        id="smart",
        name="本機比較",
        source=source or data.source,
        account_mode="independent",
        sharing=True,
        instances=instances,
    )
    plan = compile_batch(profile, lambda key, _: DECKS[key], {**data.info(), "id": profile["source"]})
    return plan, data, new_simulation(plan, data)


def play(*numbers, **kwargs):
    p, d, s = batch(*numbers, **kwargs)
    # Resume from a real serialisation boundary, after the first possible parent fill.
    mid = advance_simulation(p, d, s, 7)
    state = advance_simulation(p, d, json.loads(json.dumps(mid)), 64)
    assert state["brokerMutations"] == 0 and state["status"] == "completed"
    orders = list(state["ledger"]["orders"].values())
    assert not any(o["remaining_lots"] for o in orders)
    return state["instances"]["item0"]["nodes"], orders, state


def test_reference_inventory():
    assert set(DECKS) == {f"tw-c{i:02}" for i in range(1, 31)}
    extra = next(d for d in builtin_decks() if d["id"] == "entry-oco")
    assert set(smart_catalog.CARDS) <= {n["card"] for d in [*DECKS.values(), extra] for n in d["cards"]}
    assert all(d["presentation"]["summary"].startswith("智慧單範例・") for d in DECKS.values())


@pytest.mark.parametrize("n", range(1, 31))
def test_examples(n):
    nodes, orders, state = play(n)
    assert not state["diagnostics"]
    assert all(node["state"] == "done" for node in nodes.values())
    if n in (4, 6, 7, 20, 21):
        assert [(o["side"], o["filled_lots"]) for o in orders] == [("sell", 2)]
        assert nodes["exit"]["trigger"]["at"] == {6: "09:09", 7: "09:09", 20: "13:20"}.get(n, "09:04")
    elif n in (12, 13):
        assert nodes["child"]["activated_at"] == ("09:07" if n == 12 else "09:05")
        assert orders[0]["side"] == "buy" and orders[0]["filled_lots"] == 3
        assert all(o["side"] == "sell" for o in orders[1:])
        assert [o["filled_lots"] for o in orders[1:]] == ([1, 2] if n == 12 else [1, 1, 1])
    elif 14 <= n <= 19:
        fills = {14: [0], 15: [0, 2], 16: [2, 2, 1], 17: [2, 2, 1], 18: [2, 2, 1], 19: [3, 2]}[n]
        assert [o["filled_lots"] for o in orders] == fills
        schedule = nodes["schedule"]["schedule"]
        assert [r["filled"] for r in schedule] == fills
        if n <= 17:
            assert [r["day"] for r in schedule] == list(DAYS[: len(fills)])
        else:
            assert [r["at"] for r in schedule] == (["09:02", "09:04", "09:06"] if n == 18 else ["09:02", "09:07"])
    elif n == 22:
        assert not orders
        assert nodes["preview"]["outputs"]["notification"]["paper_intents"][0]["paper_intent"] == "preview"
    elif n == 23 or n >= 25:
        assert not orders
        alerts = nodes["alert"]["outputs"]["notification"]
        assert len(alerts) == {23: 4, 28: 5, 30: 6}.get(n, 3)
        if n == 28:
            assert all(r["symbol"] == (A if r["at"] < "09:06" else B) for r in alerts)
        if n == 30:
            assert {r["reason"] for r in alerts} == {"回落", "失聯", "待核對"}
    else:
        assert [(o["side"], o["symbol"], o["filled_lots"]) for o in orders] == [
            ("buy", {10: B, 11: C}.get(n, A), 1)
        ]
        assert nodes["signal"]["trigger"]["at"] == ("09:03" if n in (2, 9) else "09:04")
        if n == 11:
            assert [r["passed"] for r in nodes["signal"]["checks"]] == [True] * 8


def test_partial_oco_cannot_switch_sides_and_expiry_releases_balance():
    p, d, s = batch(4)
    mid = advance_simulation(p, d, s, 7)
    (order,) = mid["ledger"]["orders"].values()
    assert order["remaining_lots"] == order["filled_lots"] == 1
    d = dataset()
    for frame in d.frames[7:]:
        if A in frame.get("quotes", {}):
            frame["quotes"][A]["price"] = 95
    nodes, orders, _ = play(4, data=d)
    assert nodes["exit"]["branch"] == "停利"
    assert len(orders) == 1 and orders[0]["status"] == "canceled" and orders[0]["filled_lots"] == 1


def test_unavailable_contract_retains_signal_and_stale_data_waits():
    d = dataset()
    d.universe[1]["eligible"] = False
    nodes, orders, _ = play(10, data=d)
    assert not orders and nodes["signal"]["trigger"]["symbol"] == A
    assert B in nodes["entry"]["detail"]
    d = dataset()
    d.frames[5]["quotes"][A]["total_at"] = "09:01"
    nodes, _, _ = play(8, data=d)
    assert nodes["signal"]["trigger"]["at"] == "09:05"
    d = dataset()
    for frame in d.frames[4:]:
        frame.get("quotes", {}).pop(B, None)
    nodes, orders, _ = play(11, data=d)
    assert not orders and not nodes["signal"].get("trigger")


@pytest.mark.parametrize("case", [6, 7])
def test_lost_high_blocks_trailing_exit(case):
    d = dataset()
    d.frames[8]["kind"] = "reset"
    nodes, orders, _ = play(case, data=d)
    assert not orders and "待核對" in nodes["exit"]["detail"]


def test_data_quality_and_deterministic_ranking():
    d = dataset()
    d.universe[1]["volume"] = 3100
    del d.universe[2]["volume"]
    d = replace(d, universe=tuple(reversed(d.universe)))
    nodes, _, _ = play(26, data=d, overrides={"pool": {"count": "2"}})
    assert nodes["pool"]["outputs"]["pool"]["symbols"] == [A, B]
    assert C in nodes["pool"]["detail"]
    nodes, orders, _ = play(27, overrides={"pool": {"yVolume": "9999"}})
    assert not orders and "0 檔" in nodes["pool"]["detail"]


def test_same_pool_separate_effects_and_trigger_limits():
    _, orders, state = play(1, 23)
    assert len(state["share_receipts"]) == 1 and len(state["share_receipts"][0]["consumers"]) == 2
    assert len(orders) == 1 and orders[0]["instance"] == "item0"
    assert state["instances"]["item1"]["nodes"]["alert"]["alerts"]
    _, orders, _ = play(15, overrides={"schedule": {"limit": "104"}})
    assert len(orders) == 1 and orders[0]["filled_lots"] == 2
    nodes, orders, _ = play(1, overrides={"entry": {"limit": "80"}})
    assert nodes["signal"]["trigger"] and orders[0]["filled_lots"] == 0
    nodes, orders, _ = play(5, overrides={"signal": {"price": "150"}})
    assert nodes["signal"]["trigger"]["branch"] == "回落達標" and len(orders) == 1


def test_invalid_config_fails_before_launch():
    with pytest.raises(ProgramError) as issue:
        batch(10, source="synthetic")
    assert issue.value.code == "SMART_TAPE_REQUIRED"
    for case, overrides in [(21, {"exit": {"loss": "104"}}), (18, {"schedule": {"interval": "15", "parts": "8"}})]:
        with pytest.raises(ProgramError) as issue:
            batch(case, overrides=overrides)
        assert issue.value.code == "INVALID_RANGE"


def test_closed_day_and_resume_do_not_change_scheduled_fills_or_journal():
    p, d, _ = batch(16)
    graph = deepcopy(DECKS["tw-c16"])
    graph["cards"].append(dict(id="note", card="journal", values={}))
    graph["connections"].append(
        {"from": {"card": "schedule", "port": "receipt"}, "to": {"card": "note", "port": "upstream"}}
    )
    p = compile_batch(p["profile"], lambda *_: graph, d.info())
    whole = advance_simulation(p, d, new_simulation(p, d), 64)
    step = new_simulation(p, d)
    for _ in d.frames:
        step = advance_simulation(p, d, json.loads(json.dumps(step)), 1)
    assert step == whole
    nodes = step["instances"]["item0"]["nodes"]
    assert nodes["note"]["outputs"]["notification"]["upstream"] == nodes["schedule"]["outputs"]["receipt"]


def test_source_trial_price_gaps_and_child_expiry():
    d = dataset()
    d.frames[5]["trial"] = True
    nodes, _, _ = play(1, data=d)
    assert nodes["signal"]["trigger"]["at"] == "09:05"
    nodes, orders, _ = play(22, overrides={"preview": {"price": "104"}})
    assert nodes["preview"]["state"] == "skipped" and not orders
    nodes, orders, _ = play(12, overrides={"entry": {"lots": "10", "limit": "103"}})
    assert len(orders) == 1 and orders[0]["filled_lots"] == 9
    assert "未滿額" in nodes["child"]["detail"] and "activated_at" not in nodes["child"]
    nodes, orders, _ = play(15, overrides={"schedule": {"price": "120"}})
    assert not orders and "intent" not in nodes["schedule"]["outputs"]


@pytest.mark.parametrize("priority,branch", [("0", "停利"), ("1", "時間")])
def test_simultaneous_price_and_clock_lock_once(priority, branch):
    d = dataset()
    for frame in d.frames:
        if frame["at"] >= "13:20" and A in frame.get("quotes", {}):
            frame["quotes"][A]["price"] = 108
    nodes, orders, _ = play(21, data=d, overrides={"exit": {"take": "108", "loss": "94", "priority": priority}})
    assert len(orders) == 1 and nodes["exit"]["branch"] == branch
