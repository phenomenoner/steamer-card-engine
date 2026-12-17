from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.market_capabilities import compare

FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/market-capability-comparison.json"


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8-sig"))


def test_profiles_compare_same_requirements_and_preserve_unknown():
    doc = fixture()
    result = compare(doc)
    profiles = {row["profile"]: row for row in result["results"]}
    assert [row["status"] for row in result["results"]] == [
        "compatible", "incompatible", "incompatible"]
    assert result["broker_mutations"] == 0
    us = {row["dimension"]: row for row in profiles["us_subbrokerage_example"]["fields"]}
    assert us["market"]["status"] == "mismatch"
    assert us["entitlement"]["status"] == "unknown" and us["entitlement"]["declared"] is None
    assert {row["dimension"]: row["required"] for row in profiles["tw_odd_example"]["fields"]} == doc["requirements"]


def test_unknown_prevents_positive_compatibility_and_profile_extension():
    doc = fixture()
    doc["profiles"] = [deepcopy(doc["profiles"][0])]
    doc["profiles"][0]["dimensions"]["entitlement"] = None
    doc["requirements"]["custom_future_dimension"] = "value"
    doc["profiles"][0]["dimensions"]["custom_future_dimension"] = "value"
    assert compare(doc)["results"][0]["status"] == "unknown"


def test_reject_incomplete_and_non_synthetic_profiles():
    doc = fixture()
    del doc["profiles"][0]["dimensions"]["account"]
    with pytest.raises(ValueError, match="exactly match"):
        compare(doc)
    doc = fixture()
    doc["origin"] = "real"
    with pytest.raises(ValueError, match="synthetic"):
        compare(doc)
    doc = fixture()
    doc["profiles"][1]["id"] = doc["profiles"][0]["id"]
    with pytest.raises(ValueError, match="duplicate profile"):
        compare(doc)


def test_cli_and_duplicate_json_rejection(tmp_path):
    cmd = [sys.executable, "-m", "steamer_card_engine.market_capabilities"]
    run = subprocess.run([*cmd, str(FIXTURE)], check=True, text=True, capture_output=True)
    assert len(json.loads(run.stdout)["results"]) == 3
    path = tmp_path / "duplicate.json"
    path.write_text('{"schema":"a", "schema":"b"}', encoding="utf-8")
    run = subprocess.run([*cmd, str(path)], text=True, capture_output=True)
    assert run.returncode == 2 and "duplicate JSON key" in run.stderr
