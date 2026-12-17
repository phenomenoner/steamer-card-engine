from copy import deepcopy

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_plan import PAPER_SCOPE, blueprint_graph, default_deck
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA, compile_batch, compile_flow


def profile():
    return {
        "schema": PROFILE_SCHEMA, "id": "basket-a", "name": "雙組紙上演練", "source": "synthetic",
        "account_mode": "independent", "sharing": True,
        "instances": [{"id": "pilot-b", "deck_id": "conditions", "deck_version": 1},
                      {"id": "pilot-a", "deck_id": "conditions", "deck_version": 1}],
    }


def test_versions_effects_and_semantic_group_identity():
    graph = blueprint_graph("conditions", default_deck("conditions"))
    source = {"id": "synthetic", "sourceHash": "fixture-digest"}
    resolve = lambda key, version: graph if (key, version) == ("conditions", 1) else None
    default = profile()
    batch = compile_batch(default, resolve, source)
    assert [row["id"] for row in batch["members"]] == ["pilot-a", "pilot-b"]
    assert len(batch["share_candidates"]) == 1
    assert len(batch["share_candidates"][0]["consumers"]) == 2
    default["instances"].reverse()
    assert compile_batch(default, resolve, source)["batch_plan_id"] == batch["batch_plan_id"]
    default["instances"][0]["overrides"] = {"pool": {"count": "3"}}
    isolated = compile_batch(default, resolve, source)
    assert isolated["share_candidates"] == []
    assert isolated["batch_plan_id"] != batch["batch_plan_id"]
    assert graph["cards"][0]["values"]["count"] == "2"
    entry = next(node for node in compile_flow(graph)["plan"]["cards"] if node["id"] == "entry")
    assert entry["effect"] == "paper_order"
    assert entry["ports"]["inputs"]["pool"]["availability"] == "until_expiry"


def test_wrong_capabilities_wires_or_allocations_fail_before_a_run():
    graph = blueprint_graph("conditions", default_deck("conditions"))
    broken = deepcopy(graph)
    broken["connections"] = []
    with pytest.raises(ProgramError, match="缺少必要"):
        compile_flow(broken)
    with pytest.raises(ProgramError) as error:
        compile_batch(profile(), lambda *_: graph, {"id": "synthetic", "sourceHash": "fixed", "blueprints": ["bubble"]})
    assert error.value.code == "UNSUPPORTED_SOURCE_DECK"
    config = profile()
    config["allocations"] = [{"instance": "pilot-a", "symbol": "DEMO-A", "lots": 1}]
    with pytest.raises(ProgramError) as error:
        compile_batch(config, lambda *_: graph, {"id": "synthetic", "sourceHash": "fixed"})
    assert error.value.code == "INVALID_ALLOCATIONS"
    assert compile_flow(graph)["plan"]["scope"] == PAPER_SCOPE
