from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan, digest
from steamer_card_engine.offline_replay import check_target, evaluate


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def fixture(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def plan():
    return compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")


def profile():
    result = fixture("tw-fixture-v1.json")
    result["capabilities"] = {
        "data_fields": ["last_trade_price"],
        "worst_case_quote_age_ms": 2000,
        "max_unique_streams": 1,
    }
    return result


def codes(result):
    return [item["code"] for item in result["diagnostics"]]


def test_legacy_profile_digest_and_replay_are_preserved():
    target = fixture("tw-fixture-v1.json")
    check = check_target(plan(), target)
    replay = evaluate(plan(), target, fixture("tw-oco-exit.json"))
    assert check["status"] == replay["status"] == "ok"
    assert check["target_profile_hash"] == replay["target_profile_hash"] == digest(target)


def test_declared_capabilities_deduplicate_rules_and_enforce_budget():
    artifact = plan()
    target = profile()
    assert check_target(artifact, target)["status"] == "ok"
    second = deepcopy(artifact["plan"]["cards"][0])
    second["id"] = "second"
    for rule in second["rules"]:
        rule["input"]["symbol"] = "DEMO_B"
    artifact["plan"]["cards"].append(second)
    diagnostic = check_target(artifact, target)["diagnostics"]
    assert len(diagnostic) == 1 and diagnostic[0]["code"] == "STREAM_BUDGET_EXCEEDED"
    assert "2 unique streams" in diagnostic[0]["message"]
    target["capabilities"]["max_unique_streams"] = 2
    assert check_target(artifact, target)["status"] == "ok"


def test_missing_field_and_age_are_diagnosed_for_each_rule():
    target = profile()
    target["capabilities"]["data_fields"] = []
    target["capabilities"]["worst_case_quote_age_ms"] = 2001
    result = check_target(plan(), target)
    assert result["status"] == "incompatible"
    assert codes(result).count("DATA_FIELD_UNAVAILABLE") == 2
    assert codes(result).count("QUOTE_AGE_UNSUPPORTED") == 2
    target["capabilities"]["data_fields"] = ["last_trade_price"]
    target["max_quote_age_ms"] = 1000
    target["capabilities"]["worst_case_quote_age_ms"] = 1001
    assert codes(check_target(plan(), target)).count("QUOTE_AGE_UNSUPPORTED") == 2


@pytest.mark.parametrize("field,value", [
    ("data_fields", "last_trade_price"),
    ("worst_case_quote_age_ms", True),
    ("max_unique_streams", -1),
])
def test_malformed_capability_declarations_are_rejected(field, value):
    target = profile()
    target["capabilities"][field] = value
    with pytest.raises(ProgramError):
        check_target(plan(), target)


def test_incomplete_capability_declaration_is_rejected():
    target = profile()
    del target["capabilities"]["worst_case_quote_age_ms"]
    with pytest.raises(ProgramError):
        check_target(plan(), target)


def test_check_target_cli_reports_declared_gaps(tmp_path):
    compiled = tmp_path / "plan.json"
    target = tmp_path / "target.json"
    compiled.write_text(json.dumps(plan()), encoding="utf-8")
    inputs = profile()
    run = [sys.executable, "-I", "-m", "steamer_card_engine", "author", "check-target",
           "--plan", str(compiled), "--target", str(target), "--json"]
    target.write_text(json.dumps(inputs), encoding="utf-8")
    good = subprocess.run(run, capture_output=True, text=True, check=False)
    assert good.returncode == 0 and json.loads(good.stdout)["status"] == "ok"
    inputs["capabilities"].update(data_fields=[], worst_case_quote_age_ms=2001,
                                  max_unique_streams=0)
    target.write_text(json.dumps(inputs), encoding="utf-8")
    bad = subprocess.run(run, capture_output=True, text=True, check=False)
    assert bad.returncode == 4
    assert set(codes(json.loads(bad.stdout))) == {
        "DATA_FIELD_UNAVAILABLE", "QUOTE_AGE_UNSUPPORTED", "STREAM_BUDGET_EXCEEDED",
    }
