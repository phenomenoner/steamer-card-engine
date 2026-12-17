from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan
from steamer_card_engine.offline_compare import compare_replays
from steamer_card_engine.offline_replay import evaluate


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def replay_pair():
    target = json.loads((EXAMPLES / "tw-fixture-v1.json").read_bytes())
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    scenario.pop("expected")
    card = EXAMPLES / "tw-oco.toml"

    def result(price):
        compiled = compile_plan(card=card, bindings={"position_symbol": "DEMO_A"},
                                parameters={"exit_price": price})
        return {"schema_version": "1", "phase": "replay", **evaluate(compiled, target, scenario)}

    return result("103"), result("110")


def test_same_source_comparison_reports_a_changed_version_and_rejects_unmatched_context():
    baseline, candidate = replay_pair()
    matched = compare_replays(baseline, deepcopy(baseline))
    assert matched["status"] == "ok" and matched["first_trace_change"] is None
    changed = compare_replays(baseline, candidate)
    assert changed["status"] == "different"
    assert changed["baseline_plan"] != changed["candidate_plan"]
    assert changed["changes"]["positions"] == {
        "baseline": {"DEMO_A": 1000}, "candidate": {"DEMO_A": 2000},
    }
    assert changed["first_trace_change"]["index"] == 1
    candidate["target_profile_hash"] = "0" * 64
    incompatible = compare_replays(baseline, candidate)
    assert incompatible["status"] == "incompatible"
    assert incompatible["diagnostics"][0]["path"] == "target_profile_hash"


def test_comparison_rejects_incomplete_or_non_offline_evidence():
    baseline, candidate = replay_pair()
    for fields in ({"status": "paused"}, {"broker_mutations": 1}, {"counts": []}):
        with pytest.raises(ProgramError):
            compare_replays(baseline, {**candidate, **fields})


def test_cli_compare_reads_finished_replay_outputs(tmp_path):
    baseline, candidate = replay_pair()
    left, right = tmp_path / "left.json", tmp_path / "right.json"
    left.write_text(json.dumps(baseline), encoding="utf-8")
    right.write_text(json.dumps(candidate), encoding="utf-8")
    output = subprocess.run(
        [sys.executable, "-I", "-m", "steamer_card_engine", "replay", "compare-offline",
         "--baseline", str(left), "--candidate", str(right), "--json"],
        capture_output=True, text=True, check=False,
    )
    assert output.returncode == 5, output.stdout + output.stderr
    report = json.loads(output.stdout)
    assert report["status"] == "different"
    assert report["phase"] == "compare"
    assert report["changes"]["positions"]["candidate"]["DEMO_A"] == 2000
