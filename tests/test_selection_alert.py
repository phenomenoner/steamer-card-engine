from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine import deck_composition
from steamer_card_engine.selection_alert import _default_deck, run_fixture, select_pool

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/offline/tw-selection-alert.json"


def fixture():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_shared_version_ranking_and_preserve_existing_state():
    doc = fixture()
    result = run_fixture(doc)
    assert result["snapshots"][0]["symbols"] == ["A", "B"]
    assert result["snapshots"][0]["excluded"] == [{"symbol": "D", "reason": "missing_volume"}]
    shared = result["trace"][0]["consumers"]
    assert shared["alert"] == shared["trade"] == {"version": "v1", "symbols": ["A", "B"]}
    assert result["positions"] == doc["positions"]
    assert result["orders"] == doc["orders"]
    assert result["trace"][5]["status"] == "outside_pool"
    assert [item["symbol"] for item in result["simulated_intents"]] == ["B"]
    assert result["trace"][-1]["status"] == "expired_snapshot"
    assert result["broker_mutations"] == 0


def test_time_availability_stale_and_empty_are_distinct():
    doc = fixture()
    selection = doc["selections"][0]
    selection["observations"][0]["fields"]["volume"]["available_at"] = "2026-12-08T09:30:00+08:00"
    selection["observations"][1]["fields"]["volume"]["expires_at"] = "2026-12-08T09:00:00+08:00"
    pool = select_pool(selection)
    assert {x["reason"] for x in pool["excluded"]} >= {"not_yet_available_volume", "expired_volume"}
    doc["selections"][0]["min_volume"] = "99999"
    result = run_fixture(doc)
    assert result["trace"][0]["status"] == "empty_pool"
    assert result["trace"][1]["status"] == "empty_pool"
    assert result["trace"][-1]["status"] == "expired_snapshot"


def test_fixed_pool_and_point_in_time_validation():
    doc = fixture()
    selection = doc["selections"][0]
    selection["mode"] = "fixed"
    assert select_pool(selection)["symbols"] == ["B", "A", "C", "D"]
    selection["mode"] = "ranked"
    selection["observations"][0]["fields"]["volume"]["available_at"] = "2026-12-07T12:00:00+08:00"
    with pytest.raises(ProgramError, match="INVALID_INTERVAL"):
        select_pool(selection)


def test_alert_dedup_cooldown_stale_and_risk_independent_of_pool():
    doc = fixture()
    duplicate = deepcopy(doc["events"][1])
    duplicate["at"] = "2026-12-08T09:01:01+08:00"
    doc["events"].insert(2, duplicate)
    stale = deepcopy(doc["events"][1])
    stale.update(id="stale", at="2026-12-08T09:01:10+08:00")
    doc["events"].insert(5, stale)
    risk = {"id": "risk2", "kind": "risk", "symbol": "A", "reason": "reconcile_pending", "at": "2026-12-08T09:02:01+08:00"}
    doc["events"].insert(7, risk)
    result = run_fixture(doc)
    statuses = [(x["id"], x["status"]) for x in result["trace"]]
    assert ("breakout", "duplicate") in statuses
    assert ("breakout-repeat", "cooldown") in statuses
    assert ("stale", "stale_quote") in statuses
    assert ("risk2", "alerted") in statuses
    assert {a["reason"] for a in result["alerts"]} == {"price_volume_breakout", "disconnect", "reconcile_pending"}


def test_alert_only_has_no_intents_or_broker_mutations():
    doc = fixture()
    doc["events"] = [event for event in doc["events"] if event["kind"] != "entry"]
    result = run_fixture(doc)
    assert result["alerts"]
    assert result["simulated_intents"] == []
    assert result["broker_mutations"] == 0
    assert result["positions"] == doc["positions"] and result["orders"] == doc["orders"]


def test_cli_machine_json():
    proc = subprocess.run([sys.executable, "-m", "steamer_card_engine.selection_alert", str(EXAMPLE)], capture_output=True, text=True)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["status"] == "ok"
    proc = subprocess.run([sys.executable, "-m", "steamer_card_engine.selection_alert", "missing.json"], capture_output=True, text=True)
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["status"] == "input_error"


def test_real_preflight_binds_each_generated_snapshot_and_holds_state(monkeypatch):
    original = deck_composition.preflight
    calls = []

    def observed(deck):
        result = original(deck)
        calls.append((deepcopy(deck), deepcopy(result)))
        return result

    monkeypatch.setattr(deck_composition, "preflight", observed)
    doc = fixture()
    result = run_fixture(doc)
    assert len(calls) == 2
    for (graph, preflight), version in zip(calls, ("v1", "v2"), strict=True):
        output = graph["cards"][0]["outputs"][0]["snapshot"]
        assert output == {"id": version, "generated_at": "2026-12-08T09:00:00+08:00",
                          "expires_at": "2026-12-08T10:00:00+08:00"}
        assert {b["to"]["card"] for b in preflight["bindings"]} == {"alert", "trade"}
        assert {b["snapshot_id"] for b in preflight["bindings"]} == {version}
        assert {b["type"] for b in preflight["bindings"]} == {"PoolSnapshot"}
    refresh = result["trace"][4]
    assert refresh["held"] == {"positions": [{"symbol": "A", "state": "held_unchanged", "in_pool": False}],
                               "orders": [{"index": 0, "state": "held_unchanged", "in_pool": False}]}
    assert result["trace"][5]["status"] == "outside_pool"
    assert result["positions"] == doc["positions"] and result["orders"] == doc["orders"]
    assert [x["source_event"] for x in result["simulated_intents"]] == ["allowed-entry"]


def test_missing_wiring_and_incompatible_type_fail_preflight():
    doc = fixture()
    doc["deck"] = _default_deck()
    doc["deck"]["connections"].pop()
    with pytest.raises(ProgramError) as exc:
        run_fixture(doc)
    assert exc.value.code == "MISSING_CONNECTION"
    doc = fixture()
    doc["deck"] = _default_deck()
    doc["deck"]["cards"][1]["inputs"][0]["type"] = "SignalEvent"
    with pytest.raises(ProgramError) as exc:
        run_fixture(doc)
    assert exc.value.code == "TYPE_MISMATCH"


def test_missing_or_expired_snapshot_does_not_produce_intent():
    doc = fixture()
    doc["events"][0]["version"] = "not_available"
    with pytest.raises(ProgramError) as exc:
        run_fixture(doc)
    assert exc.value.code == "UNKNOWN_VERSION"
    doc = fixture()
    doc["events"] = [
        {"id": "missing", "kind": "entry", "symbol": "A", "at": "2026-12-08T09:00:00+08:00"},
        {"id": "expired", "kind": "pool_update", "version": "v1", "at": "2026-12-08T10:00:00+08:00"},
        {"id": "after", "kind": "entry", "symbol": "A", "at": "2026-12-08T10:00:01+08:00"}]
    result = run_fixture(doc)
    assert [x["status"] for x in result["trace"]] == ["missing_snapshot", "expired_snapshot", "expired_snapshot"]
    assert result["trace"][1]["diagnostic"]["code"] == "EXPIRED_SNAPSHOT"
    assert result["simulated_intents"] == []
    assert result["positions"] == doc["positions"] and result["orders"] == doc["orders"]
