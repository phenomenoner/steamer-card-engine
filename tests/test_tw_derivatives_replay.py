from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.tw_derivatives_replay import replay

FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/tw-derivatives.json"


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8-sig"))


def test_night_calendar_margin_option_roll_and_alias():
    result = replay(fixture())
    rows = {row["id"]: row for row in result["results"]}
    assert result["broker_mutations"] == 0
    assert rows["friday-night"]["trading_date"] == rows["saturday-night"]["trading_date"] == "2026-12-14"
    assert rows["friday-night"]["margin"]["amount"] == "100000"
    assert rows["saturday-night"]["margin"]["amount"] == "110000"
    assert rows["alias"]["reason"] == "unknown_or_alias_contract"
    assert rows["option"]["right"] == "call" and rows["option"]["strike"] == "20000"
    assert rows["roll"]["reason"] == "authorized_roll_intent_only"
    assert rows["roll"]["roll_target_margin"]["amount"] == "105000"


def test_negative_contract_margin_roll_and_expiry():
    doc = fixture()
    base = doc["events"][0]
    def case(key, **changes):
        return {**base, "id": key, **changes}
    doc["events"] = [case("unknown_margin", at="2026-12-11T08:45:00+08:00"),
                     case("off_tick", price="20000.5"),
                     case("bad_lots", lots=0),
                     case("after_expiry", at="2027-01-20T09:00:00+08:00"),
                     case("denied_roll", kind="roll", to_contract="SYNO:2026-12:option:call:20000"),
                     case("no_session", at="2026-12-14T15:00:00+08:00")]
    reasons = [row["reason"] for row in replay(doc)["results"]]
    assert reasons == ["margin_unknown", "off_tick", "invalid_lots", "expired_contract",
                       "roll_not_authorized", "calendar_or_session_unavailable"]
    doc = fixture()
    doc["contracts"][0]["multiplier"] = "0"
    with pytest.raises(ValueError, match="multiplier"):
        replay(doc)
    doc = fixture()
    doc["contracts"][2].pop("right")
    with pytest.raises(ValueError, match="right"):
        replay(doc)


def test_calendar_coverage_and_target_margin_required():
    doc = fixture()
    doc["calendar"]["night_sessions"][0]["trading_date"] = "2026-12-16"
    with pytest.raises(ValueError, match="next explicit"):
        replay(doc)
    doc = fixture()
    doc["margin"] = [row for row in doc["margin"] if row["contract"] != "SYNF:2027-01:future"]
    assert replay(doc)["results"][-1]["reason"] == "roll_target_margin_unknown"
    doc = fixture()
    doc["contracts"][0]["product_constraints"]["night_supported"] = False
    assert replay(doc)["results"][0]["reason"] == "night_capability_not_declared"


def test_cli_success_and_bad_fixture(tmp_path):
    cmd = [sys.executable, "-m", "steamer_card_engine.tw_derivatives_replay"]
    run = subprocess.run([*cmd, str(FIXTURE)], check=True, capture_output=True, text=True)
    assert json.loads(run.stdout)["broker_mutations"] == 0
    doc = deepcopy(fixture())
    doc["contracts"][0]["tick"] = "0"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    run = subprocess.run([*cmd, str(path)], capture_output=True, text=True)
    assert run.returncode == 2 and "tick must be positive" in run.stderr
