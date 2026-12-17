from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.combined_cards import evaluate


FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/tw-combined-cards.json"


def cases():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]


def test_fixture_cases_and_meaningful_outputs():
    items = cases()
    assert len(items) == 14
    results = {item["id"]: evaluate(item) for item in items}
    for item in items:
        result = results[item["id"]]
        assert [x["state"] for x in result["trace"]] == item["expected_states"]
        assert result["real_order_actions"] == 0
    assert results["three-priority"]["trace"][0]["branch"] == "time"
    assert results["or-volume"]["trace"][0]["branch"] == "volume"
    assert [x["qty"] for x in results["incremental"]["trace"] if x["state"] == "simulated_intent"] == [1, 1]
    assert results["mother-expired"]["trace"][-1]["unallocated_qty"] == 1


def test_conflicting_duplicate_and_excess_fill_rejected():
    case = deepcopy(next(c for c in cases() if c["id"] == "incremental"))
    case["events"][1]["qty"] = 2
    with pytest.raises(ValueError, match="conflicting"):
        evaluate(case)
    case = deepcopy(case)
    case["events"][1]["id"] = "new"
    with pytest.raises(ValueError, match="exceeds"):
        evaluate(case)


def test_wrong_target_type_and_wrong_monitor_are_rejected_or_blocked():
    case = deepcopy(next(c for c in cases() if c["id"] == "cross-ok"))
    case["config"]["target_capability"]["type"] = "future"
    assert evaluate(case)["trace"][0]["state"] == "target_unavailable"
    case["events"][0]["symbol"] = "OTHER"
    with pytest.raises(ValueError, match="monitor symbol"):
        evaluate(case)


def test_cli_valid_and_invalid_are_machine_readable(tmp_path):
    command = [sys.executable, "-m", "steamer_card_engine.combined_cards"]
    first = subprocess.run([*command, str(FIXTURE)], text=True, capture_output=True, check=True)
    second = subprocess.run([*command, str(FIXTURE)], text=True, capture_output=True, check=True)
    assert first.stdout == second.stdout and first.stderr == ""
    assert json.loads(first.stdout)["status"] == "ok"
    bad = tmp_path / "invalid.json"
    case = deepcopy(next(c for c in cases() if c["id"] == "incremental"))
    case["events"][1]["qty"] = 2
    bad.write_text(json.dumps({"scenarios": [case]}), encoding="utf-8")
    failure = subprocess.run([*command, str(bad)], text=True, capture_output=True, check=False)
    assert failure.returncode == 2 and json.loads(failure.stdout)["status"] == "invalid"
    assert "conflicting fill id" in json.loads(failure.stdout)["diagnostics"][0]
