from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.timed_cards import TimedCards, run_fixture


FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/tw-timed-cards.json"


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_cli_seven_cases_and_restart_parity():
    data = fixture()
    baseline = run_fixture(data)
    proc = subprocess.run([sys.executable, "-m", "steamer_card_engine.timed_cards", str(FIXTURE)],
                          capture_output=True, text=True, check=True)
    assert json.loads(proc.stdout) == baseline
    assert [x["case"] for x in baseline] == [f"TW-C{i}" for i in range(14, 21)]
    assert [[x["lots"] for x in row["state"]["actions"]] for row in baseline] == [
        [2], [2, 2], [2, 2, 1], [2, 2], [2, 2, 1], [2, 2, 1], [2]]
    for item, expected in zip(data["cases"], baseline, strict=True):
        events = item["events"]
        cut = len(events) // 2
        engine = TimedCards(item["config"])
        for event in events[:cut]:
            engine.apply(event)
        resumed = TimedCards(item["config"], json.loads(json.dumps(engine.snapshot())))
        for event in events[cut:]:
            resumed.apply(event)
        assert resumed.snapshot() == expected["state"]


def test_unknown_duplicate_and_conflicting_reports():
    case = fixture()["cases"][2]
    engine = TimedCards(case["config"])
    engine.apply(case["events"][0])
    order = engine.state["actions"][0]["order_id"]
    report = {"id": "uncertain", "kind": "report", "at": "2026-12-08T09:01:00+08:00",
              "order_id": order, "status": "unknown", "fill": 1}
    engine.apply(report)
    engine.apply(report)
    engine = TimedCards(case["config"], engine.snapshot())
    engine.apply({"id": "next", "kind": "tick", "at": "2026-12-09T09:00:00+08:00",
                  "trigger": True})
    assert len(engine.state["actions"]) == 1
    assert engine.state["filled"] == 1 and engine.state["orders"][order]["remaining"] == 1
    with pytest.raises(ValueError, match="conflicting"):
        engine.apply({**report, "fill": 0})
    with pytest.raises(ValueError, match="regression"):
        engine.apply({**report, "id": "older"})


def test_remaining_target_and_daily_cap_count_outstanding():
    case = fixture()["cases"][2]
    engine = TimedCards(case["config"])
    for event in case["events"][:2]:
        engine.apply(event)
    next_event = deepcopy(case["events"][2])
    engine.apply(next_event)
    # Two filled plus two reserved permit just one more of the five-lot target.
    engine.apply({**next_event, "id": "extra", "at": "2026-12-09T09:00:01+08:00"})
    assert [a["lots"] for a in engine.state["actions"]] == [2, 2, 1]
    assert sum(o["remaining"] for o in engine.state["orders"].values()
               if o["status"] == "working") == 3


def test_skipped_slice_and_exit_window_and_calendar():
    case = fixture()["cases"][4]
    engine = TimedCards(case["config"])
    engine.apply(case["events"][0])
    engine.apply({**case["events"][1], "at": "2026-12-08T09:01:01+08:00"})
    engine.apply(case["events"][2])
    assert [a["lots"] for a in engine.state["actions"]] == [2, 1]
    case = fixture()["cases"][6]
    engine = TimedCards(case["config"])
    engine.apply(case["events"][0])
    engine.apply(case["events"][2])
    engine.apply({"id": "holiday", "kind": "tick", "at": "2026-12-10T13:00:00+08:00"})
    assert engine.state["actions"] == []
