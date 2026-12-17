"""Author-supplied checks apply to immutable simulation inputs, never executable code."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from steamer_card_engine import workshop_batch_verify as batch
from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_v3_plan import builtin_decks

FILE = Path(__file__).resolve().parents[1] / "examples/offline/workshop-v4-probes.json"


def document():
    return json.loads(FILE.read_text(encoding="utf8"))


def make_probe(expected):
    return {"id": "own-case", "expect": {"per-fill": expected}}


@pytest.mark.parametrize("name, total", [("schedule", 28), ("alerts", 51), ("basic", 10)])
def test_explicit_examples_and_generated_branches_both_pass(name, total):
    path = FILE.with_name(f"workshop-v4-probes-{name}.json")
    proof = batch.verify_document(json.loads(path.read_text(encoding="utf-8")))
    assert proof["probe_verdict"] == "passed"
    assert proof["verdict"] == proof["automatic_verdict"] == "passed"
    assert all(m["cases"] and not m["gaps"] for m in proof["members"])
    assert sum(len(case["checks"]) for case in proof["probes"]) == total
    assert all(c["passed"] and not c["failed_checks"] for c in proof["probes"])


def test_multi_instrument_tape_changes_only_its_own_board_prints():
    doc = document()
    doc["profile"]["instances"] = [dict(id="cross", deck_id="tw-c10", deck_version=1)]
    doc["probes"] = [
        dict(
            id="watch-a-trade-b",
            steps=[
                dict(at="09:01", symbol="DEMO-A", price="102", volume=9),
                dict(at="09:01", symbol="DEMO-B", price="70", volume=2),
                dict(at="09:02", symbol="DEMO-B", price="71", volume=1),
            ],
            expect={
                "cross": {
                    "order_times": ["09:01"],
                    "triggered_at": {"signal": "09:01"},
                    "positions": {"DEMO-B": 1, "DEMO-A": 0},
                    "fills": [dict(at="09:02", symbol="DEMO-B", price="71", lots=1, side="buy")],
                }
            },
        )
    ]
    proof = batch.verify_document(doc)
    assert proof["verdict"] == proof["probe_verdict"] == "passed"
    duplicate = deepcopy(doc)
    duplicate["probes"][0]["steps"][1]["symbol"] = "DEMO-A"
    with pytest.raises(ProgramError) as exc:
        batch.verify_document(duplicate)
    assert exc.value.code == "PROBE_CLOCK"


def test_later_dates_are_not_collapsed_into_the_first_day():
    doc = json.loads(FILE.with_name("workshop-v4-probes-schedule.json").read_text(encoding="utf-8"))
    case = doc["probes"][0]
    case["expect"]["on-fill"]["order_times"] = ["09:04", "09:04"]
    proof = batch.verify_document(doc)
    wrong = [r for r in proof["probes"][0]["checks"] if not r["passed"]]
    assert len(wrong) == 1 and wrong[0]["actual"] == ["09:04", "2026-12-10 09:04"]
    assert proof["probe_verdict"] == proof["verdict"] == "failed"


def test_two_examples_are_replayable_and_match_the_unchanged_batch():
    doc = document()
    before = deepcopy(doc)
    result = batch.verify_document(doc)
    assert doc == before and result["verdict"] == "passed"
    assert result["case_count"] == 22 and len(result["probes"]) == 2
    assert all(r["passed"] and all(c["passed"] for c in r["checks"]) for r in result["probes"])
    assert batch.verify_document(json.loads(json.dumps(result["input"]))) == result
    baseline = batch.verify_document({k: v for k, v in doc.items() if k != "probes"})
    assert baseline["batch_plan_id"] == result["batch_plan_id"]
    assert baseline["input_hash"] != result["input_hash"]
    assert baseline["members"] == result["members"] and baseline["baseline"] == result["baseline"]
    assert not baseline["probes"]


def test_wrong_fill_price_and_wrong_branch_cannot_be_overruled_by_automatic_success():
    doc = document()
    doc["probes"][0]["expect"]["per-fill"]["fills"][1]["price"] = "109"
    doc["probes"][1]["expect"]["timed-exit"]["branch"]["exit"] = "停損"
    proof = batch.verify_document(doc)
    assert proof["verdict"] == "failed" and not any(m["failed"] for m in proof["members"])
    first, second = [next(r for r in p["checks"] if not r["passed"]) for p in proof["probes"]]
    assert first["field"] == "fills" and first["actual"][1]["price"] == "110"
    assert second["expected"] == {"exit": "停損"} and second["actual"] == {"exit": "時間"}


def test_notification_checks_can_falsify_an_otherwise_passing_strategy():
    doc = document()
    doc["profile"]["instances"] = [dict(id="note", deck_id="tw-c23", deck_version=1)]
    doc["probes"] = [
        dict(
            id="cooldown",
            steps=[dict(at="09:01", price="103")],
            expect={"note": {"orders": 0, "alerts": {"alert": 5}, "fills": []}},
        ),
        dict(
            id="quiet",
            steps=[dict(at="09:01", price="99")],
            expect={"note": {"orders": 0, "alerts": {"alert": 0}}},
        ),
    ]
    proof = batch.verify_document(doc)
    assert proof["verdict"] == "passed" and not proof["members"][0]["gaps"]
    assert [p["passed"] for p in proof["probes"]] == [True, True]
    doc["probes"][0]["expect"]["note"]["alerts"]["alert"] = 0
    proof = batch.verify_document(doc)
    assert proof["verdict"] == "failed" and proof["probes"][0]["checks"][1]["actual"] == {
        "alert": 5
    }


def test_correct_silence_does_not_cover_an_unreachable_notification():
    doc = document()
    doc["profile"]["instances"] = [
        dict(id="note", deck_id="tw-c23", deck_version=1, overrides={"alert": {"price": "200"}})
    ]
    doc["probes"] = [dict(id="quiet", expect={"note": {"orders": 0, "alerts": {"alert": 0}}})]
    proof = batch.verify_document(doc)
    assert proof["probe_verdict"] == "passed"
    assert proof["verdict"] == proof["automatic_verdict"] == "incomplete"
    assert proof["members"][0]["gaps"]


def test_private_deck_roundtrips_without_catalog_and_changed_pin_is_rejected(monkeypatch):
    doc = document()
    deck = deepcopy(next(d for d in builtin_decks() if d["id"] == "tw-c13"))
    deck["id"] = doc["profile"]["instances"][1]["deck_id"] = "custom-deck"
    doc["decks"] = [deck]
    proof = batch.verify_document(doc)
    serialized = json.loads(json.dumps(proof["input"]))
    assert serialized["decks"][0]["id"] == "custom-deck"
    assert batch.verify_document(serialized) == proof
    serialized["profile"]["instances"][0]["overrides"]["entry"]["lots"] = "2"
    monkeypatch.setattr(batch, "_play", lambda *_: pytest.fail("stale input replayed"))
    with pytest.raises(ProgramError) as exc:
        batch.verify_document(serialized)
    assert exc.value.code == "STALE_PREVIEW"


def test_explicit_baseline_probes_and_shared_competition_are_not_downgraded():
    doc = document()
    doc["profile"]["account_mode"] = "shared"
    doc["probes"].append(make_probe({"orders": 3}))
    result = batch.verify_document(doc)
    assert result["verdict"] == "failed" and not result["probes"][0]["passed"]
    assert result["probes"][1]["failed_checks"] == []
    assert result["probes"][-1]["source_hash"] == result["source_hash"]
    assert result["members"][1]["differences"] == 5


@pytest.mark.parametrize(
    "bad",
    [
        [],
        None,
        False,
        "orders",
        [make_probe({})],
        [{"id": "no-owner", "expect": {}}],
        [make_probe({"orders": False})],
        [make_probe({"orders": "1"})],
        [make_probe({"alerts": {"entry": 0}})],
        [make_probe({"positions": {"FAKE": 0}})],
        [make_probe({"activated_at": {"mystery": None}})],
        [make_probe({"triggered_at": {"signal": "09:56"}})],
        [make_probe({"sell_lots": -1})],
        [make_probe({"orders": 0})] * 2,
        [dict(make_probe({"orders": 0}), id="case-" + str(i)) for i in range(9)],
        [{"id": "missing", "expect": {"unknown": {"orders": 1}}}],
        [make_probe({"exec": "never"})],
        [dict(make_probe({"orders": 0}), live=False)],
        [
            make_probe(
                {"fills": [dict(symbol="DEMO-A", at="09:01", lots=1, price="100", side="other")]}
            )
        ],
    ],
)
def test_bad_inputs_never_enter_runtime(bad, monkeypatch):
    monkeypatch.setattr(batch, "_play", lambda *_: pytest.fail("invalid probe entered runtime"))
    with pytest.raises(ProgramError):
        batch.verify_document({**document(), "probes": bad})


@pytest.mark.parametrize(
    "change",
    [
        {"at": "13:30"},
        {"at": "09:02"},
        {"at": "09:00"},
        {"volume": 0},
        {"volume": 10001},
        {"price": "89.9"},
        {"price": "100.1"},
        {"price": "NaN"},
        {"symbol": "DEMO-B"},
        {"volume": True},
    ],
)
def test_steps_require_native_tick_grid_strict_time_and_positive_size(change, monkeypatch):
    doc = document()
    doc["probes"][0]["steps"][-1].update(change)
    monkeypatch.setattr(batch, "_play", lambda *_: pytest.fail("invalid tape entered runtime"))
    with pytest.raises(ProgramError):
        batch.verify_document(doc)
