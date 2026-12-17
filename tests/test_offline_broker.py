from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import compile_plan
from steamer_card_engine.offline_broker import OfflineBroker

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def broker(mode):
    plan = compile_plan(card=EXAMPLES / "tw-oco.toml", bindings={"position_symbol": "DEMO_A"})
    target = json.loads((EXAMPLES / "tw-fixture-v1.json").read_text())
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_text())
    return OfflineBroker("demo", mode, plan, target, scenario)


def test_observe_is_read_only_and_account_scoped():
    item = broker("observe")
    assert item.balances("demo")["cash"] == "0"
    assert item.positions("demo")["positions"] == {"DEMO_A": 2000}
    assert item.orders("demo")["orders"] == []
    assert item.trade_effects("demo")["events"] == []
    for method in (item.balances, item.positions, item.orders, item.trade_effects):
        with pytest.raises(PermissionError):
            method("other")
    for method in (item.submit, item.modify, item.cancel):
        with pytest.raises(PermissionError, match="read-only"):
            method("demo")


def test_paper_replays_fixture_and_returns_detached_snapshots():
    item = broker("paper")
    assert item.positions("demo")["positions"] == {"DEMO_A": 1000}
    assert Decimal(item.balances("demo")["cash"]) == Decimal("103000")
    assert item.orders("demo")["orders"][0]["state"] == "partially_filled"
    effects = item.trade_effects("demo")
    assert effects["broker_mutations"] == 0
    assert any(event["kind"] == "paper_fill" for event in effects["events"])
    item.positions("demo")["positions"].clear()
    assert item.positions("demo")["positions"] == {"DEMO_A": 1000}
    with pytest.raises(NotImplementedError):
        item.submit("demo")


def test_cli_maintained_example():
    command = [sys.executable, "-m", "steamer_card_engine.offline_broker", "--account", "demo",
               "--mode", "paper", "--card", str(EXAMPLES / "tw-oco.toml"), "--symbol", "DEMO_A",
               "--target", str(EXAMPLES / "tw-fixture-v1.json"), "--scenario",
               str(EXAMPLES / "tw-oco-exit.json")]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["trade_effects"]["broker_mutations"] == 0



def test_fixture_session_account_mismatch_is_rejected():
    plan = compile_plan(card=EXAMPLES / "tw-oco.toml", bindings={"position_symbol": "DEMO_A"})
    target = json.loads((EXAMPLES / "tw-fixture-v1.json").read_text())
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_text())
    scenario["session_fixture"] = {"account": "other", "subscription_limit": 1}
    with pytest.raises(ValueError, match="does not match"):
        OfflineBroker("demo", "observe", plan, target, scenario)
