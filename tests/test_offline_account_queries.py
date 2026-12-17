import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import compile_plan
from steamer_card_engine.offline_broker import OfflineBroker

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def inputs():
    plan = compile_plan(card=EXAMPLES / "tw-oco.toml", bindings={"position_symbol": "DEMO_A"})
    def read(name):
        return json.loads((EXAMPLES / name).read_text(encoding="utf-8-sig"))
    return plan, read("tw-fixture-v1.json"), read("tw-oco-exit.json"), read("tw-account-queries.json")


def test_queries_use_source_values_and_report_missing():
    plan, target, scenario, fixture = inputs()
    broker = OfflineBroker("demo", "paper", plan, target, scenario, account_fixture=fixture)
    settlement = broker.settlements("demo")
    assert settlement["origin"] == "synthetic" and settlement["provenance"]
    assert settlement["rows"][0]["amount"] == "102800"
    assert settlement["rows"][1]["insufficient_fields"] == ["amount"]
    pnl = broker.realized_pnl("demo")["rows"]
    assert pnl[0]["realized_pnl"] == "2600"
    assert pnl[1]["realized_pnl"] is None and pnl[1]["insufficient_fields"] == ["cost"]
    pnl[0]["cost"] = "0"
    assert broker.realized_pnl("demo")["rows"][0]["cost"] == "100000"
    for method in (broker.settlements, broker.realized_pnl):
        with pytest.raises(PermissionError):
            method("other")


def test_dataset_capability_provenance_and_scope():
    plan, target, scenario, fixture = inputs()
    broker = OfflineBroker("demo", "observe", plan, target, scenario, account_fixture=fixture)
    result = broker.dataset("demo", "daily_prices", ["symbol", "close", "volume"])
    assert result["entitlement"] == "fixture_only" and result["dataset_provenance"]
    assert result["rows"] == [{"values": {"symbol": "DEMO_A", "close": "103"},
                                "insufficient_fields": ["volume"]}]
    with pytest.raises(PermissionError):
        broker.dataset("demo", "private", ["symbol"])
    with pytest.raises(PermissionError):
        broker.dataset("other", "daily_prices", ["symbol"])
    fixture["account"] = "other"
    with pytest.raises(ValueError, match="account mismatch"):
        OfflineBroker("demo", "observe", plan, target, scenario, account_fixture=fixture)


def test_bad_amount_and_missing_fixture_fail_explicitly():
    plan, target, scenario, fixture = inputs()
    broker = OfflineBroker("demo", "observe", plan, target, scenario)
    with pytest.raises(ValueError, match="no account query fixture"):
        broker.settlements("demo")
    fixture["realized_pnl"][0]["cost"] = "NaN"
    broker = OfflineBroker("demo", "observe", plan, target, scenario, account_fixture=fixture)
    with pytest.raises(ValueError, match="invalid cost"):
        broker.realized_pnl("demo")


def test_cli_reads_inquiries_and_rejects_undeclared_dataset():
    command = [sys.executable, "-I", "-m", "steamer_card_engine.offline_broker",
               "--account", "demo", "--mode", "observe", "--symbol", "DEMO_A",
               "--card", str(EXAMPLES / "tw-oco.toml"), "--target",
               str(EXAMPLES / "tw-fixture-v1.json"), "--scenario",
               str(EXAMPLES / "tw-oco-exit.json"), "--queries",
               str(EXAMPLES / "tw-account-queries.json"), "--field", "volume", "--dataset"]
    good = subprocess.run([*command, "daily_prices"], capture_output=True, text=True, check=False)
    assert good.returncode == 0, good.stderr
    output = json.loads(good.stdout)
    assert output["dataset"]["rows"] == [{"values": {}, "insufficient_fields": ["volume"]}]
    assert output["realized_pnl"]["rows"][1]["realized_pnl"] is None
    assert output["trade_effects"]["broker_mutations"] == 0
    bad = subprocess.run([*command, "private"], capture_output=True, text=True, check=False)
    assert bad.returncode == 2 and "not declared" in bad.stderr
