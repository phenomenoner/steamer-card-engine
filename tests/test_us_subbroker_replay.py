from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.us_subbroker_replay import replay


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "offline" / "us-subbroker.json"


@pytest.fixture
def data():
    return json.loads(FIXTURE.read_bytes())


def test_cli_partial_deduplicated_fill_and_denied_requests():
    run = subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine.us_subbroker_replay",
                          "--fixture", str(FIXTURE)], capture_output=True, text=True, check=True)
    result = json.loads(run.stdout)
    assert result["origin"] == "synthetic" and result["quantity_unit"] == "shares"
    assert result["broker_mutations"] == 0 and result["case_basis"] == "independent_opening_balances"
    partial, timeout, denied, insufficient, closed = result["cases"]
    assert partial["state"] == "partially_filled" and partial["order_id"] == "P001"
    assert partial["filled_shares"] == 2 and partial["position_shares"] == 3
    assert partial["remaining_shares"] == 2
    assert partial["request_result"] == "timeout" and partial["request_attempts"] == 1
    assert partial["trade_currency"] == "USD" and partial["settlement_currency"] == "TWD"
    assert partial["spent_settlement"] == "3038" and partial["reserved_settlement"] == "3100"
    assert partial["available_settlement"] == "862"
    assert timeout["regular_session"] and timeout["settlement_currency"] == "USD"
    assert timeout["state"] == "unknown" and timeout["request_attempts"] == 1
    assert timeout["position_shares"] == 1 and timeout["reserved_settlement"] == "200"
    assert timeout["remaining_shares"] == 4
    for row, reason in ((denied, "market_data_denied"), (insufficient, "insufficient_settlement_buying_power"),
                        (closed, "outside_fixture_regular_session")):
        assert row["state"] == "denied" and row["reasons"] == [reason]
        assert row["request_attempts"] == 0 and row["request_result"] is None
        assert row["reserved_settlement"] == "0" and row["position_shares"] == 1


@pytest.mark.parametrize("index,stamp,expected", [
    (0, "2026-07-07T13:29:59Z", False), (0, "2026-07-07T13:30:00Z", True),
    (0, "2026-07-07T20:00:00Z", False), (1, "2026-12-08T13:30:00Z", False),
    (1, "2026-12-08T14:30:00Z", True), (1, "2026-12-08T21:00:00Z", False),
])
def test_explicit_eastern_calendar_uses_inclusive_open_exclusive_close(data, index, stamp, expected):
    data["cases"][index]["at"] = stamp
    assert replay(data)["cases"][index]["regular_session"] is expected


@pytest.mark.parametrize("field,foreign", [
    ("account", "different"), ("generation", 1), ("trade_date", "2026-07-06"),
    ("settlement_currency", "USD"), ("symbol", "OTHER_US"), ("intent_id", "another"),
])
def test_timeout_with_unlinked_reports_retains_original_reservation(data, field, foreign):
    data["cases"][0]["order_report"][field] = foreign
    order = replay(data)["cases"][0]
    assert order["order_id"] is None and order["state"] == "unknown"
    assert order["ignored_executions"] == 2 and order["filled_shares"] == 0
    assert order["request_attempts"] == 1 and order["reserved_settlement"] == "6200"


def test_unattributable_or_conflicting_executions_do_not_change_position(data):
    copies = data["cases"][0]["executions"]
    copies[1]["shares"] = 1
    copies.append({**copies[0], "order_id": "another", "execution_id": "unrelated"})
    copies.append({**copies[0], "generation": 1, "execution_id": "previous"})
    before = deepcopy(data)
    order = replay(data)["cases"][0]
    assert order["state"] == "unknown" and order["reasons"] == ["conflicting_execution"]
    assert order["ignored_executions"] == 2 and order["filled_shares"] == 0
    assert order["position_shares"] == 1 and order["reserved_settlement"] == "6200"
    assert data == before
    copies.reverse()
    assert replay(data)["cases"][0] == order


def test_two_distinct_execution_ids_fill_once_each_and_release_reservation(data):
    data["cases"][0]["executions"][1]["execution_id"] = "F2"
    order = replay(data)["cases"][0]
    assert order["state"] == "filled" and order["filled_shares"] == 4
    assert order["position_shares"] == 5 and order["reserved_settlement"] == "0"
    assert order["spent_settlement"] == "6076" and order["available_settlement"] == "924"


def test_undeclared_calendar_day_and_inconsistent_offset(data):
    data["cases"][0]["trade_date"] = "2026-07-03"
    assert replay(data)["cases"][0]["request_attempts"] == 0
    data["sessions"][0]["utc_offset_hours"] = -5
    with pytest.raises(ValueError, match="offset"):
        replay(data)
