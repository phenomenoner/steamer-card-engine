import json
from copy import deepcopy
from dataclasses import replace
from threading import Event

import pytest

from steamer_card_engine.workshop_sources import synthetic
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA, builtin_decks, compile_batch
from steamer_card_engine.workshop_v3_runtime import advance_simulation, control_simulation, new_simulation
from steamer_card_engine import workshop_v3_runtime as runtime


def make_plan(dataset, members, *, sharing=True, mode="independent", overrides=None):
    decks = {deck["id"]: deck for deck in builtin_decks()}
    profile = {"schema": PROFILE_SCHEMA, "id": "profile", "name": "Test", "source": dataset.source,
               "account_mode": mode, "sharing": sharing,
               "instances": [{"id": iid, "deck_id": deck, "deck_version": 1,
                              "overrides": (overrides or {}).get(iid, {})} for iid, deck in members]}
    return compile_batch(profile, lambda deck, version: deepcopy(decks[deck]), dataset.info())


def test_shared_pool_is_actual_single_computation_and_groups_keep_independent_accounts():
    dataset = synthetic()
    plan = make_plan(dataset, [("a", "conditions"), ("b", "conditions")])
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset), len(dataset.frames))
    pools = [r for r in state["share_receipts"] if r["kind"] == "pool"]
    assert len(pools) == 1
    receipt = pools[0]
    assert [c["instance"] for c in receipt["consumers"]] == ["a", "b"]
    assert receipt["result"]["symbols"] == state["instances"]["a"]["nodes"]["pool"]["outputs"]["pool"]["symbols"]
    assert state["instances"]["a"]["nodes"]["pool"] is not state["instances"]["b"]["nodes"]["pool"]
    assert state["ledger"]["accounts"]["a"] is not state["ledger"]["accounts"]["b"]
    assert all(sum(position["lots"] for position in account["positions"]) == 1
               for account in state["ledger"]["accounts"].values())
    assert state["brokerMutations"] == 0
    ticks = [r for r in state["share_receipts"] if r["kind"] == "tick_predicate" and len(r["consumers"]) == 2]
    assert ticks and any(r["result"] for r in ticks)


def test_unshared_and_shared_pool_results_match():
    dataset = synthetic()
    members = [("a", "conditions"), ("b", "conditions")]
    shared = make_plan(dataset, members)
    isolated = make_plan(dataset, members, sharing=False)
    first = advance_simulation(shared, dataset, new_simulation(shared, dataset))
    second = advance_simulation(isolated, dataset, new_simulation(isolated, dataset))
    assert len([r for r in first["share_receipts"] if r["kind"] == "pool"]) == 1
    assert len([r for r in second["share_receipts"] if r["kind"] == "pool"]) == 2
    for iid in ("a", "b"):
        assert first["instances"][iid]["nodes"]["pool"]["outputs"]["pool"] == second["instances"][iid]["nodes"]["pool"]["outputs"]["pool"]
    advance_simulation(shared, dataset, first, 100)
    advance_simulation(isolated, dataset, second, 100)
    for iid in ("a", "b"):
        assert first["ledger"]["accounts"][iid] == second["ledger"]["accounts"][iid]


def test_single_feed_slot_keeps_shared_consumers_and_reports_excluded_symbols():
    dataset = replace(synthetic(), subscription_limit=1)
    plan = make_plan(dataset, [("a", "conditions"), ("b", "conditions")])
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset))
    assert len(state["subscriptions"]) == 1
    assert list(state["subscription_owners"].values()) == [["a", "b"]]
    assert [row["instance"] for row in state["diagnostics"] if row["code"] == "SUBSCRIPTION_CAPACITY"] == ["a", "b"]
    control_simulation(plan, dataset, state, "hold_instance", instance="a")
    assert list(state["subscription_owners"].values()) == [["b"]]
    control_simulation(plan, dataset, state, "hold_instance", instance="b")
    assert state["subscriptions"] == []


def test_pause_resume_and_json_roundtrip_are_deterministic():
    dataset = synthetic()
    plan = make_plan(dataset, [("a", "conditions"), ("b", "bubble")])
    direct = advance_simulation(plan, dataset, new_simulation(plan, dataset), 100)
    resumed = new_simulation(plan, dataset)
    advance_simulation(plan, dataset, resumed, 2)
    control_simulation(plan, dataset, resumed, "pause")
    advance_simulation(plan, dataset, resumed, 10)
    assert resumed["cursor"] == 2
    resumed = json.loads(json.dumps(resumed))
    control_simulation(plan, dataset, resumed, "resume")
    advance_simulation(plan, dataset, resumed, 100)
    assert resumed == direct


def test_independent_branch_continues_when_other_pool_empty():
    dataset = synthetic()
    plan = make_plan(dataset, [("a", "conditions"), ("b", "bubble")],
                     overrides={"a": {"pool": {"min": "200"}}})
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 100)
    assert state["instances"]["a"]["nodes"]["entry"]["state"] == "skipped"
    assert any(d["code"] == "EMPTY_POOL" for d in state["diagnostics"])
    assert state["instances"]["b"]["nodes"]["exit"]["state"] == "done"


def test_slow_read_only_branch_times_out_without_holding_other_account(monkeypatch):
    release = Event()
    calculation = runtime._pool

    def slow_pool(card, params, dataset, at):
        if params["count"] == "3":
            release.wait(timeout=2)
        return calculation(card, params, dataset, at)

    monkeypatch.setattr(runtime, "_pool", slow_pool)
    monkeypatch.setattr(runtime, "POOL_TIMEOUT_SECONDS", 0.1)
    dataset = synthetic()
    plan = make_plan(dataset, [("a", "conditions"), ("b", "conditions")],
                     overrides={"a": {"pool": {"count": "3"}}})
    try:
        state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 100)
        assert any(row["instance"] == "a" and row["code"] == "COMPUTE_TIMEOUT" for row in state["diagnostics"])
        assert state["instances"]["a"]["nodes"]["entry"]["state"] == "skipped"
        assert state["instances"]["b"]["nodes"]["entry"]["state"] == "done"
        assert list({order["instance"] for order in state["ledger"]["orders"].values()}) == ["b"]
    finally:
        release.set()


def test_instance_hold_and_execution_identity():
    dataset = synthetic()
    plan = make_plan(dataset, [("a", "conditions"), ("b", "conditions")])
    state = new_simulation(plan, dataset)
    control_simulation(plan, dataset, state, "hold_instance", instance="b")
    advance_simulation(plan, dataset, state, 1)
    assert state["instances"]["a"]["nodes"]["pool"]["state"] == "done"
    assert state["instances"]["b"]["nodes"]["pool"]["state"] == "done"
    assert state["instances"]["b"]["nodes"]["entry"]["state"] == "waiting"
    assert all(owners == ["a"] for owners in state["subscription_owners"].values())
    control_simulation(plan, dataset, state, "hold_instance", instance="a")
    assert not state["subscriptions"]
    control_simulation(plan, dataset, state, "resume_instance", instance="b")
    assert state["instances"]["b"]["status"] == "running"
    assert all(owners == ["b"] for owners in state["subscription_owners"].values())
    plan2 = {**plan, "execution_nonce": "second-run"}
    first = advance_simulation(plan, dataset, new_simulation(plan, dataset), 100)
    second = advance_simulation(plan2, dataset, new_simulation(plan2, dataset), 100)
    assert set(first["ledger"]["orders"]).isdisjoint(second["ledger"]["orders"])


def test_independent_account_liquidity_does_not_change_when_another_account_joins():
    base = synthetic()
    dataset = replace(base, frames=(base.frames[0], base.frames[1],
        {"at": "09:04", "kind": "trade", "quotes": {"DEMO-A": {"price": 103, "lots": 1}}},
        {"at": "09:05", "kind": "trade", "quotes": {"DEMO-A": {"price": 102, "lots": 1}}}))
    members = [("a", "conditions"), ("b", "conditions")]

    def fills(mode):
        plan = make_plan(dataset, members, mode=mode)
        state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 4)
        return [(order["instance"], order["filled_lots"]) for order in state["ledger"]["orders"].values()]

    assert fills("independent") == [("a", 1), ("b", 1)]
    assert fills("shared") == [("a", 1), ("b", 0)]


def test_expired_pool_propagates_only_through_its_wires():
    dataset = synthetic()
    frames = (dataset.frames[0], {"at": "13:30", "kind": "trade", "quotes": {"DEMO-A": {"price": 200, "lots": 1}}})
    dataset = replace(dataset, frames=frames)
    plan = make_plan(dataset, [("a", "conditions")])
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 2)
    assert state["instances"]["a"]["nodes"]["entry"]["state"] == "expired"
    assert state["diagnostics"][-1]["code"] == "EXPIRED_SNAPSHOT"


def test_condition_order_waits_for_later_ticks_and_partially_fills():
    dataset = synthetic()
    frames = (dataset.frames[0], dataset.frames[1],
              {"at": "09:04", "kind": "trade", "quotes": {"DEMO-A": {"price": 103, "lots": 3}}},
              {"at": "09:05", "kind": "trade", "quotes": {"DEMO-A": {"price": 102, "lots": 1}}},
              {"at": "09:06", "kind": "trade", "quotes": {"DEMO-A": {"price": 102, "lots": 2}}})
    dataset = replace(dataset, frames=frames)
    plan = make_plan(dataset, [("a", "conditions")], overrides={"a": {"entry": {"lots": "3"}}})
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 3)
    order = next(iter(state["ledger"]["orders"].values()))
    assert (order["filled_lots"], order["remaining_lots"]) == (0, 3)
    assert state["ledger"]["accounts"]["a"]["reserved_cash"] == "309000"
    advance_simulation(plan, dataset, state)
    assert (order["filled_lots"], order["remaining_lots"]) == (1, 2)
    restored = json.loads(json.dumps(state))
    advance_simulation(plan, dataset, state)
    advance_simulation(plan, dataset, restored)
    assert state == restored
    assert state["status"] == "completed"
    assert next(iter(state["ledger"]["orders"].values()))["filled_lots"] == 3


def test_hold_blocks_only_new_intents_and_preserves_shared_order_priority():
    base = synthetic()
    data = replace(base, frames=(*base.frames[:6],
        {"at": "09:07", "kind": "trade", "quotes": {"DEMO-A": {"price": 96, "lots": 1}}},
        {"at": "09:08", "kind": "trade", "quotes": {"DEMO-A": {"price": 95, "lots": 2}}}))
    plan = make_plan(data, [(key, "conditions") for key in "abc"], mode="shared",
                     overrides={"a": {"entry": {"lots": "2"}}})
    state = new_simulation(plan, data)
    control_simulation(plan, data, state, "hold_instance", instance="c")
    advance_simulation(plan, data, state, 6)
    control_simulation(plan, data, state, "hold_instance", instance="a")
    assert state["subscription_owners"]["DEMO-A"] == ["a", "b"]
    state = json.loads(json.dumps(state))
    advance_simulation(plan, data, state)
    orders = {o["instance"]: o for o in state["ledger"]["orders"].values()}
    assert set(orders) == {"a", "b"}
    assert (orders["a"]["filled_lots"], orders["b"]["filled_lots"]) == (1, 0)
    advance_simulation(plan, data, state)
    assert (orders["a"]["filled_lots"], orders["b"]["filled_lots"]) == (2, 1)
    assert state["status"] == "completed" and not state["subscriptions"]
    assert state["instances"]["a"]["status"] == "held"
    assert state["brokerMutations"] == 0
    with pytest.raises(runtime.ProgramError, match="只能調整"):
        control_simulation(plan, data, state, "resume_instance", instance="a")


def test_observation_and_trigger_use_only_eligible_single_ticks_and_survive_reload():
    base = synthetic()
    ticks = [("09:04", 106, 0), ("09:05", 101, 8), ("09:06", 104, 1),
             ("09:07", 102, 2), ("09:08", 103, 3)]
    data = replace(base, frames=(*base.frames[:2], *(
        {"at": at, "kind": "trade", "quotes": {"DEMO-A": {"price": price, "lots": lots}}}
        for at, price, lots in ticks)))
    graph = next(deck for deck in builtin_decks() if deck["id"] == "conditions")
    entry = next(n for n in graph["cards"] if n["id"] == "entry")
    entry["card"] = "volume"
    entry["values"]["quantity"] = "3"
    profile = make_plan(data, [("a", "conditions"), ("b", "conditions")],
                        overrides={"b": {"entry": {"price": "110"}}})["profile"]
    plan = compile_batch(profile, lambda *_: graph, data.info())
    state = advance_simulation(plan, data, new_simulation(plan, data), 3)
    assert "observation" not in state["instances"]["a"]["nodes"]["entry"]
    advance_simulation(plan, data, state, 3)
    assert not state["ledger"]["orders"]
    assert state["instances"]["a"]["nodes"]["entry"]["observation"] == {
        "symbol": "DEMO-A", "at": "09:07", "lots": 2, "price": "102"}
    state = json.loads(json.dumps(state))
    advance_simulation(plan, data, state)
    assert state["instances"]["a"]["nodes"]["entry"]["trigger"] == {
        "symbol": "DEMO-A", "at": "09:08", "lots": 3, "price": "103"}
    other = state["instances"]["b"]["nodes"]["entry"]
    assert "trigger" not in other and other["observation"]["price"] == "104"
    assert state["brokerMutations"] == 0


def test_inflight_order_requires_reconciliation_and_cancel_releases_reservation():
    dataset = synthetic()
    frames = (dataset.frames[0], dataset.frames[1],
              {"at": "09:04", "kind": "trade", "quotes": {"DEMO-A": {"price": 103, "lots": 3}}},
              {"at": "09:05", "kind": "trade", "quotes": {"DEMO-A": {"price": 102, "lots": 1}}},
              {"at": "13:30", "kind": "close"})
    dataset = replace(dataset, frames=frames)
    plan = make_plan(dataset, [("a", "conditions")], overrides={"a": {"entry": {"lots": "3"}}})
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 100)
    assert state["status"] == "needs_reconcile"
    order = next(iter(state["ledger"]["orders"].values()))
    assert order["remaining_lots"] == 2
    assert state["ledger"]["accounts"]["a"]["reserved_cash"] == "206000"
    control_simulation(plan, dataset, state, "resume")
    assert state["status"] == "needs_reconcile"
    state = json.loads(json.dumps(state))
    control_simulation(plan, dataset, state, "cancel_order", order_id=order["id"])
    assert state["ledger"]["accounts"]["a"]["reserved_cash"] == "0"
    control_simulation(plan, dataset, state, "reconcile")
    assert state["status"] == "completed"


def test_late_position_seed_failure_is_diagnostic_and_does_not_overwrite_ledger():
    dataset = synthetic()
    frames = (dataset.frames[0],
              {"at": "09:04", "kind": "trade", "quotes": {"DEMO-A": {"price": 103, "lots": 3}}},
              {**dataset.frames[1], "at": "09:05"})
    dataset = replace(dataset, frames=frames)
    plan = make_plan(dataset, [("a", "conditions"), ("b", "bubble")])
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 100)
    assert state["inventory_seed_failed"]
    assert any(d["code"] == "INVENTORY_SEED_FAILED" for d in state["diagnostics"])
    assert state["instances"]["b"]["nodes"]["inventory"]["state"] == "unsupported"
    assert state["ledger"]["seed"] is None
