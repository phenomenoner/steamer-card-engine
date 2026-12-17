from copy import deepcopy
import json
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.workshop_plan import (
    PLAN_SCHEMA,
    blueprint_graph,
    compile_graph,
    default_deck,
    pool_symbols,
)


@pytest.mark.parametrize(("blueprint", "expected"), [
    ("conditions", ["pool", "entry"]),
    ("bubble", ["inventory", "exit"]),
    ("depth", ["pool", "score", "entry", "ownership", "cover"]),
])
def test_compiled_blueprints_bind_typed_ports_to_card_version(blueprint, expected):
    graph = blueprint_graph(blueprint, default_deck(blueprint))
    result = compile_graph(graph)
    assert result["schema"] == PLAN_SCHEMA
    assert result["plan"]["order"] == expected
    assert all(len(card["card_version"]) == 64 for card in result["plan"]["cards"])
    assert all("type" in connection for connection in result["plan"]["connections"])


def test_fanout_and_canonical_identity_ignore_declaration_order():
    graph = blueprint_graph("conditions", default_deck("conditions"))
    graph["cards"].append({"id": "report", "card": "journal", "values": {}})
    graph["connections"].append({"from": {"card": "pool", "port": "receipt"},
                                 "to": {"card": "report", "port": "upstream"}})
    result = compile_graph(graph)
    assert result["plan"]["order"] == ["pool", "entry", "report"]
    graph["cards"].reverse()
    graph["connections"].reverse()
    graph["cards"][1]["values"]["price"] = "102.0"
    assert compile_graph(graph) == result
    graph["cards"][1]["values"]["price"] = "102.1"
    assert compile_graph(graph)["plan_id"] != result["plan_id"]


@pytest.mark.parametrize(("change", "code", "path"), [
    ("missing", "MISSING_CONNECTION", "deck.cards.entry.inputs.pool"),
    ("type", "TYPE_MISMATCH", "deck.connections.0"),
    ("scope", "SCOPE_MISMATCH", "deck.cards.1.scope.session"),
    ("parameter", "INVALID_PARAMETER", "deck.cards.1.values.price"),
])
def test_diagnostics_locate_the_first_invalid_boundary(change, code, path):
    graph = blueprint_graph("conditions", default_deck("conditions"))
    if change == "missing":
        graph["connections"].clear()
    elif change == "type":
        graph["connections"][0]["from"]["port"] = "receipt"
    elif change == "scope":
        graph["cards"][1]["scope"] = {"market": "TW", "session": "TW_INTRADAY_ODD_LOT"}
    else:
        graph["cards"][1]["values"]["price"] = "102.01"
    with pytest.raises(ProgramError) as captured:
        compile_graph(graph)
    assert (captured.value.code, captured.value.path) == (code, path)


def test_presentation_annotates_real_nodes_without_changing_the_execution_plan():
    graph = blueprint_graph("bubble", default_deck("bubble"))
    original = compile_graph(graph)
    graph["presentation"] = {"summary": "依庫存檢查出場條件。", "notes": {"exit": "檢查這個組合的紙上部位。"}}
    assert compile_graph(graph) == original
    for extra, code in [({"notes": {"missing": "備註"}}, "MISSING_CARD"),
                        ({"summary": "x" * 241}, "INVALID_DESCRIPTION"),
                        ({"notes": []}, "EXPECTED_TABLE"), ({"connections": []}, "UNKNOWN_FIELD")]:
        with pytest.raises(ProgramError) as error:
            compile_graph({**graph, "presentation": extra})
        assert error.value.code == code


def test_cycle_diagnostic_identifies_one_of_the_closing_wires():
    graph = blueprint_graph("conditions", default_deck("conditions"))
    graph["cards"] += [{"id": card, "card": "journal", "values": {}} for card in ("first", "second")]
    for source, target in (("first", "second"), ("second", "first")):
        graph["connections"].append({"from": {"card": source, "port": "receipt"},
                                     "to": {"card": target, "port": "upstream"}})
    with pytest.raises(ProgramError) as captured:
        compile_graph(graph)
    assert captured.value.code == "DIRECTED_CYCLE"
    assert captured.value.path in {"deck.connections.1", "deck.connections.2"}


def test_pool_expiry_is_distinct_from_valid_empty_result():
    snapshot = {
        "as_of": "2026-12-09T08:45:00+08:00",
        "expires_at": "2026-12-09T09:01:00+08:00",
        "symbols": [],
    }
    assert pool_symbols(snapshot, "2026-12-09T09:00:00+08:00", "entry.pool") == []
    for now, code in [("08:44", "FUTURE_SNAPSHOT"), ("09:01", "EXPIRED_SNAPSHOT")]:
        with pytest.raises(ProgramError) as captured:
            pool_symbols(snapshot, f"2026-12-09T{now}:00+08:00", "entry.pool")
        assert (captured.value.code, captured.value.path) == (code, "entry.pool")


def test_cli_api_and_replay_share_plan_identity(tmp_path):
    deck = default_deck("conditions")
    request = {"blueprint": "conditions", "deck": deck}
    client = TestClient(create_app())
    api = client.post("/api/offline/workshop/compile", json=request)
    assert api.status_code == 200
    plan_path = tmp_path / "blueprint.json"
    plan_path.write_text(json.dumps(request), encoding="utf-8")
    cli = subprocess.run(
        [sys.executable, "-m", "steamer_card_engine.workshop_api", "--compile", str(plan_path)],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(cli.stdout) == api.json()
    run_result = client.post("/api/offline/workshop/replay",
                             json={"source": "synthetic", "decks": {"conditions": deepcopy(deck)}})
    assert run_result.status_code == 200
    assert run_result.json()["frames"][-1]["runs"][0]["planId"] == api.json()["plan_id"]


def test_one_graph_format_can_compile_reference_cards_for_the_new_scope():
    key = "conditions"
    graph = blueprint_graph(key, default_deck(key))
    graph["scope"]["session"] = "TW_INTRADAY_ODD_LOT"
    with pytest.raises(ProgramError) as mismatch:
        compile_graph(graph)
    assert mismatch.value.code == "UNSUPPORTED_CARD_SCOPE"
    graph["cards"] = graph["cards"][:1]
    graph["connections"] = []
    compiled = compile_graph(graph)
    assert compiled["plan"]["scope"]["session"] == "TW_INTRADAY_ODD_LOT"


def test_local_capability_endpoint_distinguishes_account_data_units_and_external_permission(tmp_path):
    client = TestClient(create_app(workshop_database=tmp_path / "workshop.sqlite3"))
    root = "/api/offline/workshop/"
    data = client.get(root + "capabilities").json()
    assert len(data["externalGates"]) == 6
    assert not any(gate["allowed"] for gate in data["externalGates"])
    request = {"market": "TW", "session": "TW_INTRADAY_ODD_LOT", "account": "offline_paper",
               "data": "reference-only", "shares": 1}
    assert client.post(root + "capabilities/check", json=request).json()["sharesPerUnit"] == 1
    for key, value in [("shares", 1000), ("account", "live"), ("data", "provider")]:
        assert client.post(root + "capabilities/check", json={**request, key: value}).status_code == 422
    for gate in data["externalGates"]:
        assert client.post(root + "external-gates/check", json={"action": gate["id"]}).json()["allowed"] is False
    forged = client.post(root + "external-gates/check", json={"action": "LIVE-03", "allowed": True})
    assert forged.status_code == 422
