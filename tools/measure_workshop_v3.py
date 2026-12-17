"""Compare offline executors and measure V3 computation reuse with a 30-symbol fixture."""
from collections import Counter
from dataclasses import replace
import argparse
import json
from statistics import median
from time import perf_counter

from steamer_card_engine.card_program import digest
from steamer_card_engine.workshop_api import configured_paths
from steamer_card_engine.workshop_plan import default_deck
from steamer_card_engine.workshop_replay import replay
from steamer_card_engine.workshop_sources import dataset_for, synthetic
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA, builtin_decks, compile_batch
from steamer_card_engine.workshop_v3_runtime import advance_simulation, control_simulation, new_simulation


def sample(operation, repeats=15):
    samples = []
    result = None
    for _ in range(repeats):
        start = perf_counter()
        result = operation()
        samples.append(round((perf_counter() - start) * 1000, 3))
    return result, {"median_ms": median(samples), "max_ms": max(samples), "repeats": repeats}


def v3_plan(dataset, members, sharing):
    decks = {deck["id"]: deck for deck in builtin_decks()}
    profile = {"schema": PROFILE_SCHEMA, "id": "measure", "name": "離線量測", "source": dataset.source,
               "account_mode": "independent", "sharing": sharing,
               "instances": [{"id": f"member-{index}", "deck_id": key, "deck_version": 1}
                             for index, key in enumerate(members)]}
    return compile_batch(profile, lambda key, _: decks[key], dataset.info()) | {"execution_nonce": "measure-same-identity"}


def run_v3(dataset, members, sharing):
    plan = v3_plan(dataset, members, sharing)
    return advance_simulation(plan, dataset, new_simulation(plan, dataset), len(dataset.frames))


def stateful_probe(dataset):
    plan = v3_plan(dataset, ["depth", "depth"], True)
    state = advance_simulation(plan, dataset, new_simulation(plan, dataset), 2)
    control_simulation(plan, dataset, state, "hold_instance", instance="member-1")
    state = advance_simulation(plan, dataset, state, 2)
    state = json.loads(json.dumps(state))
    control_simulation(plan, dataset, state, "resume_instance", instance="member-1")
    a, b = (state["instances"][key]["nodes"]["score"] for key in ("member-0", "member-1"))
    assert a.get("streak") != b.get("streak") and a["state"] != b["state"]
    return {"cursor":state["cursor"], "score_states": [a["state"], b["state"]],
            "streaks":[a.get("streak"), b.get("streak")], "shared_streak_would_change_result":True}


def compare_captures():
    results = {}
    for source, deck in (("synthetic", "conditions"), ("bubble-demo", "bubble"),
                         ("depth-demo", "depth"), ("depth-trial", "depth")):
        paths = configured_paths(source)
        if paths is None:
            results[source] = {"status": "no-local-recording"}
            continue
        dataset = dataset_for(source, {}, paths)
        prior, old_time = sample(lambda: replay(dataset, {deck: default_deck(deck)}), repeats=5)
        current, new_time = sample(lambda: run_v3(dataset, [deck], True), repeats=5)
        prior_run = prior["frames"][-1]["runs"][0]
        instance = current["instances"]["member-0"]
        assert current["brokerMutations"] == prior["brokerMutations"] == 0
        results[source] = {
            "source_hash": dataset.source_hash, "broker_mutations": 0,
            "v2": {"timing": old_time, "replay_id": prior["replayId"], "frames": prior["framesSeen"],
                   "remaining_lots": prior_run["remainingLots"],
                   "ledger": prior_run["ledger"] if source == "synthetic" else None,
                   "steps": [row["state"] for row in prior_run["steps"] if row]},
            "v3": {"timing": new_time, "plan_id": current["batch_plan_id"], "frames": current["cursor"],
                   "remaining_lots": sum(p["lots"] for p in current["ledger"]["accounts"]["member-0"]["positions"]),
                   "orders": [{k: order[k] for k in ("side", "filled_lots")} for order in current["ledger"]["orders"].values()],
                   "steps": {key: value["state"] for key, value in instance["nodes"].items()}},
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configured-captures", action="store_true")
    if parser.parse_args().configured_captures:
        print(json.dumps(compare_captures(), indent=2, default=str))
        return
    original = synthetic()
    members = ["conditions", "bubble", "depth"]
    v2, old_time = sample(lambda: replay(original, {key: default_deck(key) for key in members}))
    v3, new_time = sample(lambda: run_v3(original, members, True))
    universe = original.universe + tuple(
        {"symbol": f"DEMO-{index}", "reference": 100, "volume": 2000 - index, "eligible": True}
        for index in range(26)
    )
    load = replace(original, universe=universe, source_hash=digest([original.source_hash, universe]))
    off, off_time = sample(lambda: run_v3(load, ["conditions"] * 8, False))
    on, on_time = sample(lambda: run_v3(load, ["conditions"] * 8, True))
    assert on["instances"] == off["instances"] and on["ledger"] == off["ledger"]
    assert on["brokerMutations"] == off["brokerMutations"] == v2["brokerMutations"] == v3["brokerMutations"] == 0
    print(json.dumps({
        "source": original.source_hash, "load": load.source_hash,
        "v2": {"timing": old_time, "replay_id": v2["replayId"], "frames": v2["framesSeen"]},
        "v3_three_baseline": {"timing": new_time, "frames": v3["cursor"],
                              "status": v3["status"], "nodes": {
                                  instance: {key: value["state"] for key, value in state["nodes"].items()}
                                  for instance, state in v3["instances"].items()}},
        "v3_eight": {"symbols": len(universe), "frames": len(load.frames), "sharing_off": off_time, "sharing_on": on_time,
                     "off_counts": dict(Counter(row["kind"] for row in off["share_receipts"])),
                     "on_counts": dict(Counter(row["kind"] for row in on["share_receipts"])),
                     "equal_instances_and_ledger": True, "broker_mutations": 0},
        "stateful_pause_resume": stateful_probe(original),
    }, indent=2))


if __name__ == "__main__":
    main()
