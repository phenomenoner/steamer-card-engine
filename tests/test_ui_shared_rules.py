import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from steamer_card_engine.dashboard.api import create_app


FIXTURES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def run_module(module: str, *args: str, stdin: str = "") -> dict:
    proc = subprocess.run(
        [sys.executable, "-I", "-m", module, *args], input=stdin,
        capture_output=True, text=True, check=True,
    )
    return json.loads(proc.stdout)


@pytest.mark.parametrize(("profit", "loss", "lots", "trigger", "cash", "shares", "denied"), [
    ("105.00", "97.00", 2, "take_profit", "103000", 1000, 0),
    ("110.00", "101.00", 2, "stop_loss", "206000", 0, 0),
    ("105.00", "97.00", 3, "take_profit", "0", 2000, 1),
])
def test_workbench_and_cli_replay_the_same_edited_card(
    tmp_path, profit, loss, lots, trigger, cash, shares, denied,
):
    request = {"symbol": "DEMO_A", "take_profit": profit, "stop_loss": loss, "lots": lots}
    with TestClient(create_app()) as client:
        response = client.post("/api/offline/replay", json=request)
    assert response.status_code == 200
    web = response.json()
    native_stdin = run_module("steamer_card_engine.demo_workbench", stdin=json.dumps(request))
    assert native_stdin == web

    artifact = tmp_path / "plan.json"
    run_module(
        "steamer_card_engine", "author", "compile", "--card", str(FIXTURES / "tw-oco.toml"),
        "--bind", "position_symbol=DEMO_A", "--param", f'take_profit="{profit}"',
        "--param", f'stop_loss="{loss}"', "--param", f"lots={lots}", "--out", str(artifact),
        "--json",
    )
    # The workbench replays arbitrary form inputs without the default run's count expectations.
    scenario = json.loads((FIXTURES / "tw-oco-exit.json").read_text(encoding="utf-8"))
    del scenario["expected"]
    scenario_path = tmp_path / "scenario.json"
    scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
    cli = run_module(
        "steamer_card_engine", "replay", "evaluate", "--plan", str(artifact),
        "--target", str(FIXTURES / "tw-fixture-v1.json"), "--scenario", str(scenario_path), "--json",
    )
    cli_envelope = {"schema_version", "phase", "compiler_version"}
    ui_context = {"parameters", "input_events", "card_version"}
    assert {k: v for k, v in cli.items() if k not in cli_envelope} == {
        k: v for k, v in web.items() if k not in ui_context
    }
    assert web["parameters"] == request and web["input_events"] == scenario["events"]
    assert [event["rule_id"] for event in cli["trace"] if event["kind"] == "intent"] == [trigger]
    assert cli["cash"] == cash and cli["positions"]["DEMO_A"] == shares
    assert cli["counts"].get("risk_denied", 0) == denied
    assert cli["broker_mutations"] == 0
