from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan
from steamer_card_engine.offline_replay import evaluate
from steamer_card_engine.paper_store import evaluate_journaled


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def shared_inputs(tmp_path):
    template = (EXAMPLES / "tw-oco.toml").read_text(encoding="utf-8")
    (tmp_path / "strict.toml").write_text(
        template.replace("value_max_age_ms = 2000", "value_max_age_ms = 500"),
        encoding="utf-8",
    )
    (tmp_path / "relaxed.toml").write_text(template, encoding="utf-8")
    (tmp_path / "deck.toml").write_text(
        'schema_version = "1"\nid = "shared"\nmarket = "TW"\n'
        'session = "TW_REGULAR_BOARD_LOT"\n'
        '[[cards]]\nid = "strict"\ntemplate = "strict.toml"\n'
        'symbols = { position_symbol = "DEMO_A" }\n'
        '[[cards]]\nid = "relaxed"\ntemplate = "relaxed.toml"\n'
        'symbols = { position_symbol = "DEMO_A" }\n', encoding="utf-8",
    )
    artifact = compile_plan(deck=tmp_path / "deck.toml")
    target = json.loads((EXAMPLES / "tw-fixture-v1.json").read_bytes())
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    scenario.pop("expected")
    scenario["positions"] = {"DEMO_A": 4000}

    def quote(key, at, available):
        return {"id": key, "kind": "quote", "at": at, "available_at": available,
                "symbol": "DEMO_A", "price": "105", "quantity_shares": 1000,
                "match_kind": "regular_trade"}

    scenario["events"] = [
        quote("preopen", "2026-12-08T08:59:59+08:00", "2026-12-08T09:00:00+08:00"),
        quote("stale", "2026-12-08T09:00:00+08:00", "2026-12-08T09:00:03+08:00"),
        quote("delayed", "2026-12-08T09:00:03+08:00", "2026-12-08T09:00:04+08:00"),
        quote("fresh", "2026-12-08T09:00:05+08:00", "2026-12-08T09:00:05+08:00"),
        quote("fill", "2026-12-08T09:00:06+08:00", "2026-12-08T09:00:06+08:00"),
    ]
    scenario["events"].insert(4, deepcopy(scenario["events"][3]))
    return artifact, target, scenario


def test_shared_quotes_respect_each_card_age_and_ordered_single_volume(tmp_path):
    artifact, target, scenario = shared_inputs(tmp_path)
    result = evaluate(artifact, target, scenario)
    assert result == evaluate(artifact, target, scenario)
    assert [(row["event_id"], row.get("card_id")) for row in result["trace"]
            if row["kind"] == "intent"] == [("delayed", "relaxed"), ("fresh", "strict")]
    assert [(row["event_id"], row.get("reason")) for row in result["trace"]
            if row["kind"] == "ignored_quote"] == [
                ("preopen", "ineligible_session_or_match"), ("stale", "stale_quote")]
    fills = [row for row in result["trace"] if row["kind"] == "paper_fill"]
    assert [(row["event_id"], row["quantity_shares"]) for row in fills] == [
        ("fresh", 1000), ("fill", 1000)]
    assert fills[0]["order_id"] == fills[1]["order_id"] == result["orders"][0]["order_id"]
    assert result["orders"][1]["remaining_shares"] == 2000
    assert result["counts"]["duplicate_event"] == 1
    assert result["positions"] == {"DEMO_A": 2000}
    assert result["broker_mutations"] == 0
    database = tmp_path / "journal.sqlite"
    assert evaluate_journaled(artifact, target, scenario, database, "shared", stop_after=3)[
        "status"] == "paused"
    resumed = evaluate_journaled(artifact, target, scenario, database, "shared")
    assert {key: resumed[key] for key in result} == result


def test_shared_clock_rejects_availability_regression_and_future_event(tmp_path):
    artifact, target, scenario = shared_inputs(tmp_path)
    scenario["events"] = [scenario["events"][2], scenario["events"][1]]
    with pytest.raises(ProgramError) as error:
        evaluate(artifact, target, scenario)
    assert error.value.code == "INVALID_EVENT_ORDER"
    scenario["events"] = [deepcopy(scenario["events"][0])]
    scenario["events"][0]["available_at"] = "2026-12-08T09:00:02+08:00"
    with pytest.raises(ProgramError) as error:
        evaluate(artifact, target, scenario)
    assert error.value.code == "INVALID_EVENT_ORDER"
