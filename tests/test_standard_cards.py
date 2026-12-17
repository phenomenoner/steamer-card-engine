from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.standard_cards import evaluate


FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/tw-standard-cards.json"


def test_all_synthetic_scenarios_and_no_order_actions():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert len(payload["scenarios"]) == 12
    for scenario in payload["scenarios"]:
        result = evaluate(scenario)
        assert [event["state"] for event in result["trace"]] == scenario["expected_states"], scenario["id"]
        assert result["order_actions"] == 0
        assert result["integration"] == "standalone_offline_signal_only"


def test_gap_waits_until_explicit_reconciliation_and_retains_high():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    scenario = deepcopy(next(s for s in payload["scenarios"] if s["id"] == "trail-gap"))
    scenario["events"].append({"time": 3, "observed_at": 3, "day": "D1", "quality": "valid",
                               "price": "105", "reconciled": True, "confirmed_high": "110"})
    assert [x["state"] for x in evaluate(scenario)["trace"]] == ["needs_reconciliation", "signal"]


def test_cli_is_deterministic_machine_json_and_invalid_input(tmp_path):
    command = [sys.executable, "-m", "steamer_card_engine.standard_cards", str(FIXTURE)]
    first = subprocess.run(command, capture_output=True, text=True, check=True)
    second = subprocess.run(command, capture_output=True, text=True, check=True)
    assert first.stdout == second.stdout and first.stderr == ""
    assert json.loads(first.stdout)["status"] == "ok"
    bad = tmp_path / "bad.json"
    bad.write_text('{"scenarios": [{"card": "bad"}]}', encoding="utf-8")
    error = subprocess.run([*command[:-1], str(bad)], capture_output=True, text=True, check=False)
    assert error.returncode == 2 and json.loads(error.stdout)["status"] == "invalid"


def test_rejects_unordered_or_future_observations():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    scenario = deepcopy(payload["scenarios"][0])
    scenario["events"][0]["observed_at"] = 2
    with pytest.raises(ValueError):
        evaluate(scenario)
