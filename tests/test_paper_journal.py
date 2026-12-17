from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan
from steamer_card_engine.offline_replay import evaluate
from steamer_card_engine.paper_store import PaperJournal, evaluate_journaled


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def inputs():
    artifact = compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")
    target = json.loads((EXAMPLES / "tw-fixture-v1.json").read_bytes())
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    return artifact, target, scenario


def test_pause_and_resume_preserve_partial_order_and_ignore_duplicate(tmp_path):
    data = inputs()
    database = tmp_path / "paper.sqlite"
    paused = evaluate_journaled(*data, database, "demo", stop_after=5)
    assert paused["status"] == "paused" and paused["journal_events"] == 5
    assert paused["orders"][0]["state"] == "partially_filled"
    assert paused["orders"][0]["remaining_shares"] == 1000
    resumed = evaluate_journaled(*data, database, "demo")
    baseline = evaluate(*data)
    assert {key: resumed[key] for key in baseline} == baseline
    assert resumed["journal_generation"] == 2 and resumed["broker_mutations"] == 0
    assert resumed["journal_events"] == len(data[2]["events"])
    with closing(sqlite3.connect(database)) as readback:
        assert readback.execute("SELECT count(*) FROM paper_event_v1").fetchone() == (6,)


def test_fence_survives_independent_connections_and_stale_release(tmp_path):
    database = tmp_path / "paper.sqlite"
    now = 100

    def clock():
        return now

    with closing(sqlite3.connect(database)) as first, closing(sqlite3.connect(database)) as second:
        previous = PaperJournal(first, now=clock, lease_ms=10)
        current = PaperJournal(second, now=clock, lease_ms=10)
        one = previous.claim("demo", "identity")
        with pytest.raises(ProgramError) as error:
            current.claim("demo", "identity")
        assert error.value.code == "PAPER_OWNER_BUSY"
        assert current.claim("other", "another").generation == 1
        now += 10
        two = current.claim("demo", "identity")
        previous.release(one)
        assert two.generation == one.generation + 1
        with pytest.raises(ProgramError) as error:
            previous.append(one, 0, {"id": "stale"}, [{"kind": "intent"}])
        assert error.value.code == "PAPER_OWNER_LOST"
        current.append(two, 0, {"id": "current"}, [{"kind": "intent"}])
        assert len(list(current.rows("demo"))) == 1
        assert len(list(current.rows("other"))) == 0


def test_two_card_instances_share_one_position_reservation(tmp_path):
    _, target, scenario = inputs()
    card_text = (EXAMPLES / "tw-oco.toml").read_text(encoding="utf-8")
    deck_text = (EXAMPLES / "tw-oco-deck.toml").read_text(encoding="utf-8")
    (tmp_path / "tw-oco.toml").write_text(card_text, encoding="utf-8")
    first, _, instance = deck_text.partition("[[cards]]")
    second = instance.replace('"demo-oco"', '"second-oco"')
    deck = tmp_path / "two-oco.toml"
    deck.write_text(first + "[[cards]]" + instance + "\n[[cards]]" + second, encoding="utf-8")
    artifact = compile_plan(deck=deck)
    scenario.pop("expected")
    result = evaluate(artifact, target, scenario)
    assert result["counts"]["intent"] == 2
    assert result["counts"]["risk_denied"] == 1
    assert result["counts"]["paper_order"] == 1
    assert result["positions"] == {"DEMO_A": 1000}


def test_unknown_then_rejection_prevents_fill_and_history_tampering_blocks_resume(tmp_path):
    artifact, target, scenario = inputs()
    scenario.pop("expected")
    order_id = evaluate(artifact, target, scenario)["orders"][0]["order_id"]
    first = {"id": "unknown", "kind": "report", "at": "2026-12-08T09:00:02+08:00",
             "order_id": order_id, "status": "unknown"}
    last = {"id": "reject", "kind": "report", "at": "2026-12-08T09:00:04+08:00",
            "order_id": order_id, "status": "rejected"}
    scenario["events"].insert(4, first)
    scenario["events"].append(last)
    database = tmp_path / "paper.sqlite"
    unknown = evaluate_journaled(artifact, target, scenario, database, "demo", stop_after=6)
    assert unknown["orders"][0]["state"] == "unknown"
    assert unknown["orders"][0]["remaining_shares"] == 2000
    assert "paper_fill" not in unknown["counts"]
    rejected = evaluate_journaled(artifact, target, scenario, database, "demo")
    assert rejected["orders"][0]["state"] == "rejected"
    assert rejected["positions"] == {"DEMO_A": 2000}
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE paper_event_v1 SET effects='[]' WHERE seq=2")
    with pytest.raises(ProgramError) as error:
        evaluate_journaled(artifact, target, scenario, database, "demo")
    assert error.value.code == "PAPER_JOURNAL_MISMATCH"
