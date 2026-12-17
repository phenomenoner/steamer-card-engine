from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.overseas_derivatives_replay import replay

FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/overseas-derivatives.json"


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8-sig"))


def test_fixture_scopes_coverage_and_separates_sources():
    output = replay(fixture())
    rows = {item["id"]: item for item in output["results"]}
    assert output["broker_mutations"] == 0 and output["entitlement"] == "not_established"
    assert rows["q-covered"]["status"] == "observed"
    assert rows["q-uncovered"]["reason"] == "market_data_not_declared"
    assert rows["pending"]["reason"] == "incomplete_report_identity"
    assert rows["intent"]["reason"] == "local_intent_only"
    assert rows["duplicate"]["reason"] == "duplicate_execution"
    assert rows["option-quote"]["status"] == "observed"
    assert rows["option-fill"]["status"] == "recorded"
    assert output["execution_ledger_net_lots"] == {
        "SYN_CME:ALPHA:2027-03-19:future": 2,
        "SYN_ICE:BETA:2027-04-16:option:put:100": -1,
    }
    assert output["position_snapshots"][0]["net_lots"] == 5
    assert output["contracts"][1]["right"] == "put"
    assert [item["currency"] for item in output["contracts"]] == ["USD", "EUR"]


def test_identity_account_exchange_and_unmatched_are_fail_closed():
    doc = fixture()
    fill = doc["events"][5]
    doc["events"] += [dict(fill, id="wrong-account", account="other", execution_id="new"),
                      dict(fill, id="wrong-exchange", exchange="SYN_ICE", execution_id="new"),
                      dict(fill, id="missing", order_id=None, execution_id="new"),
                      dict(fill, id="unknown", order_id="other", execution_id="new"),
                      dict(fill, id="alias", contract="ALPHA:near", execution_id="new")]
    rows = {item["id"]: item for item in replay(doc)["results"]}
    assert [rows[x]["reason"] for x in ("wrong-account", "wrong-exchange", "missing", "unknown", "alias")] == [
        "account_mismatch", "exchange_mismatch", "incomplete_execution_identity",
        "order_identity_not_matched", "unknown_or_alias_contract"]


def test_invalid_contract_and_coverage():
    doc = fixture()
    doc["contracts"][0]["tick"] = "0"
    with pytest.raises(ValueError, match="tick"):
        replay(doc)
    doc = fixture()
    doc["market_data_coverage"][0]["exchange"] = "SYN_ICE"
    with pytest.raises(ValueError, match="coverage"):
        replay(doc)
    doc = fixture()
    doc["contracts"][1].pop("right")
    with pytest.raises(ValueError, match="option"):
        replay(doc)


def test_cli_fixture_and_invalid_fixture(tmp_path):
    cmd = [sys.executable, "-m", "steamer_card_engine.overseas_derivatives_replay"]
    run = subprocess.run([*cmd, str(FIXTURE)], check=True, capture_output=True, text=True)
    assert json.loads(run.stdout)["broker_mutations"] == 0
    doc = deepcopy(fixture())
    doc["origin"] = "real"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    run = subprocess.run([*cmd, str(path)], capture_output=True, text=True)
    assert run.returncode == 2 and "synthetic" in run.stderr
