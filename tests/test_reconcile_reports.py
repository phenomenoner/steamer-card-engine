from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.reconcile_reports import reconcile


FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/tw-reconcile-reports.json"


@pytest.fixture
def data():
    return json.loads(FIXTURE.read_bytes())


def test_cli_reconstructs_partial_and_retains_unidentified_order():
    result = subprocess.run(
        [sys.executable, "-I", "-m", "steamer_card_engine.reconcile_reports", "--fixture",
         str(FIXTURE)], capture_output=True, text=True, check=True,
    )
    readback = json.loads(result.stdout)
    assert readback["scope"]["generation"] == 2 and readback["ignored_batches"] == 1
    assert readback["mode"] == "offline_paper" and readback["broker_mutations"] == 0
    assert readback["positions"] == {"DEMO_A": 4000} and readback["reconciliation"] == "pending"
    partial, missing = readback["orders"]
    assert partial["state"] == "partially_filled" and partial["commissioned_shares"] == 2000
    assert partial["filled_shares"] == partial["reserved_shares"] == 1000
    assert missing["state"] == "unknown" and missing["commissioned_shares"] is None
    assert missing["reconciliation"] == "pending" and missing["reserved_shares"] == 1000


@pytest.mark.parametrize("field,foreign", [
    ("generation", 1), ("account", "other"), ("market", "US"),
    ("session", "TW_INTRADAY_ODD_LOT"), ("trade_date", "2026-12-07"),
])
def test_only_attributable_current_scope_affects_position(data, field, foreign):
    data["batches"][1]["scope"][field] = foreign
    result = reconcile(data)
    assert result["positions"] == data["opening_positions"] and result["ignored_batches"] == 2
    assert all(row["filled_shares"] == 0 and row["reserved_shares"] == row["requested_shares"]
               and row["state"] == "unknown" for row in result["orders"])


def test_negative_reconstructed_cash_position_stays_pending(data):
    data["opening_positions"]["DEMO_A"] = 0
    data["in_flight"] = data["in_flight"][:1]
    result = reconcile(data)
    assert result["orders"][0]["filled_shares"] == 1000
    assert result["position_conflicts"] == ["DEMO_A"]
    assert result["reconciliation"] == "pending"


@pytest.mark.parametrize("field,value", [("price", "106"), ("quantity_shares", 500)])
def test_conflicting_fill_never_uses_first_arrival_but_independent_fill_survives(data, field, value):
    fills = data["batches"][1]["executions"]
    fills[1][field] = value
    fills.append({**fills[0], "execution_id": "f2"})
    result = reconcile(data)
    fills.reverse()
    assert reconcile(data) == result
    order = result["orders"][0]
    assert order["filled_shares"] == 1000 and result["positions"] == {"DEMO_A": 4000}
    assert order["reasons"] == ["conflicting_execution"] and order["reserved_shares"] == 1000
    assert order["reconciliation"] == "pending"


def test_distinct_executions_of_equal_price_and_size_count_separately(data):
    data["batches"][1]["executions"][1]["execution_id"] = "f2"
    data["in_flight"][0]["side"] = "buy"
    result = reconcile(data)
    assert result["positions"] == {"DEMO_A": 7000}
    assert result["orders"][0]["state"] == "filled" and result["orders"][0]["reserved_shares"] == 0


def test_ambiguous_broker_order_number_missing_ids_and_empty_reports_preserve_reservations(data):
    data["in_flight"][1]["order_id"] = "P001"
    batch = data["batches"][1]
    batch["executions"].append({"order_id": "", "execution_id": "f3",
                                "quantity_shares": 1000, "price": "105"})
    result = reconcile(data)
    assert result["unattributed_reports"] == 4 and result["positions"] == data["opening_positions"]
    for row in result["orders"]:
        assert row["state"] == "unknown" and "ambiguous_order_id" in row["reasons"]
        assert row["filled_shares"] == 0 and row["reserved_shares"] == row["requested_shares"]
    batch.update(orders=[], executions=[])
    assert reconcile(data)["orders"] == result["orders"]


def test_missing_execution_id_and_unconfirmed_order_do_not_undo_confirmed_fill(data):
    batch = data["batches"][1]
    batch["orders"] = [{"order_id": "P001", "status": "unknown"}]
    del batch["executions"][1]["execution_id"]
    before = deepcopy(data)
    result = reconcile(data)
    order = result["orders"][0]
    assert order["commissioned_shares"] is None and order["state"] == "unknown"
    assert order["filled_shares"] == order["reserved_shares"] == 1000
    assert "missing_execution_id" in order["reasons"] and result["broker_mutations"] == 0
    assert data == before


def test_excess_execution_total_never_applies_an_arbitrary_subset(data):
    batch = data["batches"][1]
    batch["executions"].append({**batch["executions"][0], "execution_id": "f2",
                                "quantity_shares": 2000})
    order = reconcile(data)["orders"][0]
    assert order["filled_shares"] == 0 and order["reserved_shares"] == 2000
    assert order["reasons"] == ["execution_total_exceeds_order"]


def test_order_with_empty_report_status_keeps_reservation(data):
    batch = data["batches"][1]
    batch["orders"] = [{"order_id": "P001", "status": ""}]
    batch["executions"] = []
    order = reconcile(data)["orders"][0]
    assert order["state"] == "unknown" and order["reconciliation"] == "pending"
    assert order["reserved_shares"] == 2000 and order["commissioned_shares"] is None
