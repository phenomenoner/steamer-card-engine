from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan, load_plan
from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.offline_replay import check_target, evaluate


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"
REQUEST = {"symbol": "DEMO_A", "take_profit": "105", "stop_loss": "97", "lots": 2}


def example_json(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine", *args],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)


def test_agent_compiles_checks_replays_and_repairs_with_closed_stdin(tmp_path):
    card = tmp_path / "card.toml"
    output = tmp_path / "plan.json"
    source = (EXAMPLES / "tw-oco.toml").read_text(encoding="utf-8")
    card.write_text(source.replace('quantity = "parameters.lots"',
                                   'quantity = "parameters.stop_loss"'), encoding="utf-8")
    compile_args = ("author", "compile", "--card", str(card), "--bind", "position_symbol=DEMO_A",
                    "--out", str(output), "--json")
    rejected = cli(*compile_args)
    error = json.loads(rejected.stdout)["diagnostics"][0]
    assert rejected.returncode == 3 and rejected.stderr == ""
    assert (error["code"], error["path"], error["file"]) == (
        "UNIT_MISMATCH", "card.intents.exit.quantity", "card.toml",
    )
    assert source.splitlines()[error["line"] - 1].startswith("quantity =")
    assert not output.exists()

    card.write_text(source, encoding="utf-8")
    accepted = cli(*compile_args)
    assert accepted.returncode == 0 and accepted.stderr == ""
    valid = json.loads(output.read_bytes())
    assert json.loads(accepted.stdout)["plan_id"] == valid["plan_id"]
    target = EXAMPLES / "tw-fixture-v1.json"
    result = cli("author", "check-target", "--plan", str(output), "--target", str(target), "--json")
    assert result.returncode == 0 and not result.stderr
    limited = example_json("tw-fixture-v1.json")
    limited["contracts"]["OTHER"] = limited["contracts"].pop("DEMO_A")
    limited_file = tmp_path / "limited.json"
    limited_file.write_text(json.dumps(limited), encoding="utf-8")
    result = cli("author", "check-target", "--plan", str(output), "--target", str(limited_file),
                 "--json")
    assert result.returncode == 4
    assert {item["code"] for item in json.loads(result.stdout)["diagnostics"]} == {
        "SYMBOL_UNSUPPORTED"
    }
    replay_args = ("replay", "evaluate", "--plan", str(output), "--target", str(target),
                   "--scenario", str(EXAMPLES / "tw-oco-exit.json"), "--json")
    baseline = cli(*replay_args)
    assert baseline.returncode == 0 and not baseline.stderr
    assert cli(*replay_args).stdout == baseline.stdout
    replay = json.loads(baseline.stdout)
    assert replay["origin"] == "synthetic" and replay["broker_mutations"] == 0
    assert replay["positions"] == {"DEMO_A": 1000} and replay["cash"] == "103000"
    assert [item["rule_id"] for item in replay["trace"] if item["kind"] == "intent"] == [
        "take_profit"
    ]
    assert [item["state"] for item in replay["trace"] if item["kind"] == "paper_fill"] == [
        "partially_filled"
    ]
    with pytest.raises(ProgramError, match="Plan content has changed"):
        valid["plan"]["cards"][0]["rules"][0]["threshold"] = "107"
        load_plan(valid)


def test_delayed_preopen_event_and_conflicting_event_are_distinguished():
    compiled = compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")
    profile = example_json("tw-fixture-v1.json")
    scenario = example_json("tw-oco-exit.json")
    scenario.pop("expected")
    quote = {**scenario["events"][1], "price": "108", "at": "2026-12-08T08:59:59+08:00",
             "available_at": "2026-12-08T09:00:00+08:00"}
    scenario["events"] = [quote]
    result = evaluate(compiled, profile, scenario)
    assert result["counts"] == {"ignored_quote": 1}
    assert result["trace"][0]["reason"] == "ineligible_session_or_match"
    bad = deepcopy(quote)
    bad["price"] = "109"
    scenario["events"].append(bad)
    with pytest.raises(ProgramError) as error:
        evaluate(compiled, profile, scenario)
    assert error.value.code == "CONFLICTING_EVENT"


def test_profile_rejects_off_tick_intent_and_outside_calendar():
    profile = example_json("tw-fixture-v1.json")
    scenario = example_json("tw-oco-exit.json")
    card = EXAMPLES / "tw-oco.toml"
    off_tick = compile_plan(card=card, bindings={"position_symbol": "DEMO_A"},
                            parameters={"exit_price": "103.25"})
    assert check_target(off_tick, profile)["diagnostics"][0]["code"] == "INVALID_PRICE_STEP"
    on_tick = compile_plan(card=card, bindings={"position_symbol": "DEMO_A"})
    assert check_target(on_tick, profile)["status"] == "ok"
    scenario["trade_date"] = "2026-12-09"
    with pytest.raises(ProgramError) as error:
        evaluate(on_tick, profile, scenario)
    assert error.value.code == "CLOSED_SESSION"


def test_demo_desktop_web_and_cli_share_compiler_plan(tmp_path):
    output = tmp_path / "plan.json"
    client = TestClient(create_app())
    accepted = client.post("/api/offline/replay", json=REQUEST)
    assert accepted.status_code == 200
    payload = accepted.json()
    assert payload["mode"] == "offline_paper" and payload["origin"] == "synthetic"
    assert payload["broker_mutations"] == 0 and payload["card_version"] == "0.1.0"
    assert len(payload["input_events"]) == 6
    desktop = subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine.demo_workbench"],
                             input=json.dumps(REQUEST), capture_output=True, text=True, check=False)
    assert desktop.returncode == 0 and not desktop.stderr
    assert json.loads(desktop.stdout) == payload
    author = cli("author", "compile", "--card", str(EXAMPLES / "tw-oco.toml"),
                 "--bind", "position_symbol=DEMO_A", "--param", 'take_profit="105"',
                 "--param", 'stop_loss="97"', "--param", "lots=2", "--out", str(output), "--json")
    assert author.returncode == 0 and not author.stderr
    assert json.loads(author.stdout)["plan_id"] == payload["plan_id"]

    invalid = client.post("/api/offline/replay", json={**REQUEST, "stop_loss": "106"})
    assert invalid.status_code == 422
    assert invalid.json()["diagnostics"][0]["code"] == "CONSTRAINT_FAILED"
    assert client.post("/api/offline/replay", json={**REQUEST, "source": "external"}).status_code == 422
    assert client.post("/api/offline/replay", content=b" " * 4097).status_code == 422
