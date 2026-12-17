from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.tw_special_trades_replay import replay


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "offline" / "tw-special-trades.json"


@pytest.fixture
def data():
    return json.loads(FIXTURE.read_bytes())


def select(data, case_id):
    case = next(row for row in data["cases"] if row["id"] == case_id)
    data["cases"] = [case]
    return case


def test_cli_cash_credit_ordinary_obligations_and_conditional_stages():
    run = subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine.tw_special_trades_replay",
                          "--fixture", str(FIXTURE)], capture_output=True, text=True, check=True)
    result = json.loads(run.stdout)
    assert result["broker_mutations"] == 0 and result["stage_source"] == "local_fixture"
    cash, day, margin, short, credit, denied, staged = result["cases"]
    assert cash["reported_buy_shares"] == 1000 and cash["potential_offset_shares"] is None
    assert day["potential_offset_shares"] == day["unpaired_sell_shares"] == 1000
    assert margin["legs"][0]["condition"] == "MARGIN" and short["legs"][0]["condition"] == "SHORT_SELLING"
    for row in (margin, short):
        assert row["ordinary_credit_flow"] == {
            "opening_trade_shares": 1000, "closing_trade_shares": 0, "outstanding_balance_shares": None,
        }
        assert row["potential_offset_shares"] is None
    assert credit["potential_offset_shares"] == credit["unpaired_buy_shares"] == 1000
    assert credit["reported_sell_shares"] == 1000 and credit["settlement_confirmation"] == "unavailable"
    assert denied["generic_inventory_shares"] == 5000 and denied["local_trigger_met"] is True
    assert denied["local_stage"] == "capability_unavailable"
    assert staged["local_stage"] == "paper_staged" and staged["report_evidence"] == "pending"


@pytest.mark.parametrize("owner", ["accounts", "products", "credit_offset_agreements"])
def test_missing_capability_or_agreement_does_not_erase_past_matched_fills(data, owner):
    case = select(data, "credit-pair")
    data[owner] = {}
    case["generic_inventory_shares"] = 60000
    result = replay(data)["cases"][0]
    assert result["local_stage"] != "paper_staged" and result["potential_offset_shares"] is None
    assert result["reported_buy_shares"] == 2000 and result["reported_sell_shares"] == 1000


@pytest.mark.parametrize("field,value", [
    ("TradeDate", "2026-12-07"), ("Account", "other"), ("StockID", "DEMO_B"), ("BrokerId", "X111"),
])
def test_offset_cannot_cross_scope_or_consume_unfilled_orders(data, field, value):
    case = select(data, "credit-pair")
    batch = case["batches"][0]
    other = deepcopy(batch)
    other["scope"][field] = value
    case["batches"].append(other)
    batch["executions"] = batch["executions"][:1]
    result = replay(data)["cases"][0]
    assert result["ignored_batches"] == 1 and result["report_evidence"] == "pending"
    assert result["potential_offset_shares"] == 0 and result["reported_sell_shares"] == 0


@pytest.mark.parametrize("code", ["3", 4, "9"])
def test_normal_margin_never_inferred_from_unverified_numeric_mapping(data, code):
    batch = select(data, "margin-buy")["batches"][0]
    batch["executions"][0]["OrdClass"] = code
    row = replay(data)["cases"][0]
    assert row["report_evidence"] == "pending" and row["reported_buy_shares"] == 0


def test_contradictory_duplicate_and_incomplete_identity_keep_independent_leg(data):
    batch = select(data, "credit-pair")["batches"][0]
    batch["executions"][2]["Price"] = "101"
    batch["executions"].append({**batch["executions"][0], "OrderNo": None})
    row = replay(data)["cases"][0]
    assert row["unlinked_reports"] == 1 and row["report_evidence"] == "pending"
    assert row["reported_buy_shares"] == 2000 and row["reported_sell_shares"] == 0
    assert "conflicting_execution" in row["legs"][1]["reasons"]


def test_unmet_condition_does_not_stage_and_leg_cannot_be_claimed_twice(data):
    trigger = select(data, "conditional-staged")["local_trigger"]
    trigger["last_price"] = "99"
    row = replay(data)["cases"][0]
    assert row["local_stage"] == "waiting_for_local_trigger" and row["reported_buy_shares"] == 0
    cash = json.loads(FIXTURE.read_bytes())["cases"][0]
    data["cases"] = [cash, {**cash, "id": "double-count"}]
    with pytest.raises(ValueError, match="multiple legs"):
        replay(data)
