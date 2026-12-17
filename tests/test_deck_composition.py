from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.deck_composition import preflight

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/offline/tw-deck-composition.json"


def deck():
    return json.loads(EXAMPLE.read_text(encoding="utf-8-sig"))


def test_shared_pool_and_deterministic_order():
    doc = deck()
    result = preflight(doc)
    assert result["order"] == ["select", "alert", "trade"]
    assert [(item["to"]["card"], item["snapshot_id"]) for item in result["bindings"]] == [
        ("alert", "pool-1"), ("trade", "pool-1"),
    ]
    doc["cards"].reverse()
    doc["connections"].reverse()
    assert preflight(doc) == result


def test_card_cannot_claim_a_different_output_type():
    doc = deck()
    doc["cards"][0]["kind"] = "trade"
    check(doc, "UNSUPPORTED_CARD_OUTPUT", "deck.cards[0].outputs[0].type")


def check(doc, code, path):
    with pytest.raises(ProgramError) as error:
        preflight(doc)
    assert (error.value.code, error.value.path) == (code, path)


def test_missing_and_duplicate_ports_and_connections():
    doc = deck()
    doc["connections"][0]["from"]["port"] = "absent"
    check(doc, "MISSING_PORT", "deck.connections[0].from.port")
    doc = deck()
    doc["cards"][1]["inputs"].append(deepcopy(doc["cards"][1]["inputs"][0]))
    check(doc, "DUPLICATE_PORT", "deck.cards[1].inputs[1].name")
    doc = deck()
    doc["connections"].append(deepcopy(doc["connections"][0]))
    check(doc, "DUPLICATE_CONNECTION", "deck.connections[2].to")
    doc = deck()
    doc["connections"].pop()
    check(doc, "MISSING_CONNECTION", "deck.cards[2].inputs[0]")


def test_incompatible_types_and_scope():
    doc = deck()
    doc["cards"][1]["inputs"][0]["type"] = "SignalEvent"
    check(doc, "TYPE_MISMATCH", "deck.connections[0]")
    for dimension in ("market", "session", "frequency"):
        doc = deck()
        doc["cards"][1]["inputs"][0]["scope"][dimension] = "different"
        check(doc, "SCOPE_MISMATCH", "deck.connections[0]")


def test_snapshot_time_boundaries():
    doc = deck()
    del doc["cards"][0]["outputs"][0]["snapshot"]
    check(doc, "REQUIRED_FIELD", "deck.cards[0].outputs[0].snapshot")
    doc = deck()
    doc["fixture_time"] = "2026-12-08T08:59:59+08:00"
    check(doc, "FUTURE_SNAPSHOT", "deck.cards[0].outputs[0].snapshot.generated_at")
    doc["fixture_time"] = "2026-12-08T13:30:00+08:00"
    check(doc, "EXPIRED_SNAPSHOT", "deck.cards[0].outputs[0].snapshot.expires_at")
    doc["fixture_time"] = "2026-12-08T09:00:00+08:00"
    assert preflight(doc)["status"] == "ok"
    doc["fixture_time"] = "2026-12-08T09:00:00"
    check(doc, "INVALID_TIME", "deck.fixture_time")


def test_cycle():
    doc = deck()
    port = {"name": "feedback", "type": "SignalEvent", "scope": doc["cards"][0]["outputs"][0]["scope"]}
    doc["cards"][0]["inputs"].append(deepcopy(port))
    doc["cards"][1]["outputs"].append(deepcopy(port))
    doc["connections"].append({"from": {"card": "alert", "port": "feedback"}, "to": {"card": "select", "port": "feedback"}})
    check(doc, "DIRECTED_CYCLE", "deck.connections[0]")


def test_cli_json_success_and_invalid(tmp_path):
    result = subprocess.run([sys.executable, "-m", "steamer_card_engine.deck_composition", str(EXAMPLE)], capture_output=True, text=True)
    assert result.returncode == 0
    assert json.loads(result.stdout)["status"] == "ok"
    path = tmp_path / "bad.json"
    doc = deck()
    doc["connections"].pop()
    path.write_text(json.dumps(doc), encoding="utf-8")
    result = subprocess.run([sys.executable, "-m", "steamer_card_engine.deck_composition", str(path)], capture_output=True, text=True)
    assert result.returncode == 3
    assert json.loads(result.stdout)["diagnostics"][0]["code"] == "MISSING_CONNECTION"


def test_cli_argument_error_is_json():
    result = subprocess.run([sys.executable, "-m", "steamer_card_engine.deck_composition"], capture_output=True, text=True)
    assert result.returncode == 2
    assert json.loads(result.stdout)["diagnostics"][0]["path"] == "arguments"


def test_web_preview_uses_the_same_preflight_and_limits_the_request():
    client = TestClient(create_app())
    route = "/api/offline/deck-preflight"
    doc = deck()
    valid = client.post(route, json=doc)
    assert valid.status_code == 200
    assert valid.json() == preflight(doc)
    doc["connections"].clear()
    invalid = client.post(route, json=doc)
    assert invalid.status_code == 422
    assert invalid.json()["diagnostics"][0]["code"] == "MISSING_CONNECTION"
    assert client.post(route, content=b'{"schema":0,"schema":1}').status_code == 400
    assert client.post(route, content=b" " * 32_769).status_code == 413
