from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan
from steamer_card_engine.offline_replay import evaluate
from steamer_card_engine.paper_activation import combine_plans


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def inputs(tmp_path):
    (tmp_path / "tw-oco.toml").write_bytes((EXAMPLES / "tw-oco.toml").read_bytes())
    deck = (EXAMPLES / "tw-oco-deck.toml").read_text(encoding="utf-8")
    plans = []
    for name in ("first", "second"):
        path = tmp_path / f"{name}.toml"
        path.write_text(deck.replace("example.tw.oco-deck", name), encoding="utf-8")
        plans.append(compile_plan(deck=path))
    target = json.loads((EXAMPLES / "tw-fixture-v1.json").read_bytes())
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    scenario.pop("expected")
    return plans, target, scenario


def test_independent_decks_share_reservations_and_one_match_volume(tmp_path):
    plans, target, scenario = inputs(tmp_path)
    combined, mapping = combine_plans(plans)
    assert combine_plans(plans[::-1]) == (combined, mapping)
    assert len({m["instance_id"] for m in mapping["instances"]}) == 2
    assert {m["card_id"] for m in mapping["instances"]} == {"demo-oco"}
    assert set(mapping["plan_ids"]) == {p["plan_id"] for p in plans}
    result = evaluate(combined, target, scenario)
    assert result["counts"]["intent"] == 2
    assert result["counts"]["risk_denied"] == 1
    assert result["counts"]["paper_order"] == 1
    assert result["positions"] == {"DEMO_A": 1000}
    assert result["broker_mutations"] == 0

    scenario["positions"]["DEMO_A"] = 4000
    result = evaluate(combined, target, scenario)
    assert result["counts"]["paper_order"] == 2
    assert sum(o["remaining_shares"] for o in result["orders"]) == 3000
    assert result["positions"] == {"DEMO_A": 3000}


def test_cli_restart_and_changed_plan_set_rejected(tmp_path):
    plans, target, scenario = inputs(tmp_path)
    paths = []
    for index, value in enumerate([*plans, target, scenario]):
        path = tmp_path / f"{index}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        paths.append(path)
    journal = tmp_path / "journal.sqlite"

    def call(plan_paths, *extra):
        args = [sys.executable, "-I", "-m", "steamer_card_engine", "replay", "evaluate"]
        for path in plan_paths:
            args.extend(["--activate-plan", str(path)])
        args.extend(["--target", str(paths[2]), "--scenario", str(paths[3]), "--journal",
                     str(journal), "--account", "demo", "--json", *extra])
        return subprocess.run(args, capture_output=True, text=True, check=False)

    paused = call(paths[:2], "--stop-after", "3")
    assert paused.returncode == 0, paused.stdout + paused.stderr
    before = json.loads(paused.stdout)
    assert before["status"] == "paused" and before["counts"]["risk_denied"] == 1
    resumed = call(paths[1::-1])
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    result = json.loads(resumed.stdout)
    combined, mapping = combine_plans(plans)
    baseline = evaluate(combined, target, scenario)
    assert {key: result[key] for key in baseline} == baseline
    assert result["activation"] == before["activation"] == mapping
    assert result["journal_generation"] == 2
    changed = call(paths[:1])
    assert changed.returncode == 3
    assert json.loads(changed.stdout)["diagnostics"][0]["code"] == "PAPER_IDENTITY_MISMATCH"


def test_independent_decks_share_cash_reservation(tmp_path):
    _, target, scenario = inputs(tmp_path)
    template = tmp_path / "tw-oco.toml"
    template.write_text(template.read_text(encoding="utf-8").replace(
        'side = "sell"', 'side = "buy"'), encoding="utf-8")
    plans = [compile_plan(deck=tmp_path / f"{name}.toml") for name in ("first", "second")]
    scenario["cash"] = "300000"
    combined, _ = combine_plans(plans)
    result = evaluate(combined, target, scenario)
    assert result["counts"]["paper_order"] == 1
    assert result["counts"]["risk_denied"] == 1
    assert next(row for row in result["trace"] if row["kind"] == "risk_denied")["reason"] == (
        "insufficient_available_cash"
    )


def test_duplicate_and_tampered_plans_rejected(tmp_path):
    plans, _, _ = inputs(tmp_path)
    with pytest.raises(ProgramError, match="only be activated once"):
        combine_plans([plans[0], plans[0]])
    tampered = deepcopy(plans[1])
    tampered["plan"]["cards"][0]["rules"][0]["threshold"] = "106"
    with pytest.raises(ProgramError) as error:
        combine_plans([plans[0], tampered])
    assert error.value.code == "PLAN_HASH_MISMATCH"
