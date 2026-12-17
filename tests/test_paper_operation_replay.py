from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.paper_operation_replay import replay


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "offline" / "tw-paper-operations.json"


@pytest.fixture
def fixture():
    return json.loads(FIXTURE.read_bytes())


def select(fixture, identifier):
    case = next(case for case in fixture["cases"] if case["id"] == identifier)
    fixture["cases"] = [case]
    return case


def test_cli_send_replace_cancel_timeout_and_late_reports():
    run = subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine.paper_operation_replay",
                          "--fixture", str(FIXTURE)], capture_output=True, text=True, check=True)
    report = json.loads(run.stdout)
    assert report["broker_mutations"] == 0 and report["mode"] == "offline_paper"
    linked, keyless, missing, amend, canceled, ambiguous, conflict = report["cases"]
    assert linked["state"] == "partially_filled" and linked["filled_shares"] == 1000
    assert linked["request_attempts"] == 1 and linked["reserved_shares"] == 1000
    assert keyless["state"] == "working" and keyless["order_id"] == "P001"
    assert missing["state"] == "unknown" and missing["order_id"] is None
    assert missing["unmatched_executions"] == 1 and missing["reserved_shares"] == 2000
    assert amend["last_confirmed_limit"] == "104" and amend["remaining_shares"] == 1000
    assert canceled["state"] == "canceled" and canceled["reserved_shares"] == 0
    assert canceled["filled_shares"] == 1000 and canceled["remaining_shares"] == 1000
    for row, reason in ((ambiguous, "ambiguous_acknowledgment"),
                        (conflict, "contradictory_acknowledgments")):
        assert row["reconciliation"] == "pending" and row["state"] == "unknown"
        assert row["request_attempts"] == 1 and reason in row["reasons"]
        assert row["filled_shares"] == row["reserved_shares"] == 1000


@pytest.mark.parametrize("action,case_id", [("send", "send-linked"), ("replace", "amend-price"),
                                            ("cancel", "cancel-original")])
def test_dispatch_interruption_reopens_same_observation_without_resend(fixture, action, case_id):
    case = select(fixture, case_id)
    final = deepcopy(fixture)
    case["batches"][0]["acknowledgments"] = []
    first = replay(fixture)["cases"][0]
    second = replay(final)["cases"][0]
    assert first["state"] == "unknown" and "missing_acknowledgment" in first["reasons"]
    assert first["request_attempts"] == second["request_attempts"] == 1
    assert first["reserved_shares"] == (2000 if action == "send" else 1000)
    assert second["acknowledgment"] == "accepted"
    case["transport"] = "before_dispatch"
    before = replay(fixture)["cases"][0]
    assert before["request_attempts"] == 0
    assert before["state"] == ("not_sent" if action == "send" else "partially_filled")


@pytest.mark.parametrize("field,value", [
    ("account", "other"), ("generation", True), ("generation", 2), ("market", "US"),
    ("trade_date", "2026-12-07"), ("session", "TW_INTRADAY_ODD_LOT"),
])
def test_scope_owns_both_acknowledgments_and_executions(fixture, field, value):
    case = select(fixture, "cancel-original")
    case["batches"][0]["scope"][field] = value
    row = replay(fixture)["cases"][0]
    assert row["ignored_batches"] == 1 and row["filled_shares"] == 0
    assert row["state"] == "unknown" and row["reserved_shares"] == 2000


def test_ambiguous_original_never_dispatches_or_applies_fill(fixture):
    case = select(fixture, "amend-price")
    case["owners"].append({"intent_id": "unrelated", "order_id": "P001"})
    row = replay(fixture)["cases"][0]
    assert row["request_attempts"] == 0 and row["reconciliation"] == "pending"
    assert row["order_id"] is None and row["filled_shares"] == 0
    assert "original_order_ambiguous" in row["reasons"]


def test_report_with_wrong_key_cannot_use_the_correct_order_id_as_fallback(fixture):
    case = select(fixture, "amend-price")
    case["batches"][0]["acknowledgments"][0]["client_key"] = "wrong"
    row = replay(fixture)["cases"][0]
    assert row["state"] == "unknown" and row["last_confirmed_limit"] == "103"
    assert row["requested_limit"] == "104" and row["reserved_shares"] == 1000


def test_explicit_rejection_of_amend_or_cancel_preserves_original(fixture):
    case = select(fixture, "amend-price")
    case["batches"][0]["acknowledgments"][0]["status"] = "rejected"
    row = replay(fixture)["cases"][0]
    assert row["acknowledgment"] == "rejected" and row["last_confirmed_limit"] == "103"
    assert row["state"] == "partially_filled" and row["reserved_shares"] == 1000
    case["action"] = case["batches"][0]["acknowledgments"][0]["action"] = "cancel"
    del case["new_limit"]
    assert replay(fixture)["cases"][0]["reserved_shares"] == 1000


def test_conflicting_execution_and_paper_only_authority(fixture):
    case = select(fixture, "cancel-original")
    case["batches"][0]["executions"][1]["price"] = "104"
    row = replay(fixture)["cases"][0]
    assert row["state"] == "unknown" and "conflicting_execution" in row["reasons"]
    assert row["reserved_shares"] == 2000
    fixture["context"]["mode"] = "observe"
    with pytest.raises(ProgramError) as denied:
        replay(fixture)
    assert denied.value.code == "PAPER_AUTHORITY_REQUIRED"


def test_linked_fill_survives_a_contradictory_send_rejection(fixture):
    case = select(fixture, "send-linked")
    for ack in case["batches"][0]["acknowledgments"]:
        ack["status"] = "rejected"
    row = replay(fixture)["cases"][0]
    assert row["state"] == "unknown" and row["filled_shares"] == 1000
    assert row["reserved_shares"] == 1000 and "rejection_conflicts_with_execution" in row["reasons"]


@pytest.mark.parametrize("case_id,key,state", [("amend-price", None, "partially_filled"),
                                                ("cancel-original", "cancel-key", "canceled")])
def test_each_amendment_or_cancel_accepts_unique_scoped_proof_with_or_without_key(
        fixture, case_id, key, state):
    case = select(fixture, case_id)
    case["client_key"] = case["batches"][0]["acknowledgments"][0]["client_key"] = key
    result = replay(fixture)["cases"][0]
    assert result["state"] == state and result["acknowledgment"] == "accepted"
    case["other_pending"].append({"action": case["action"], "client_key": key, "order_id": "P001"})
    ambiguous = replay(fixture)["cases"][0]
    assert ambiguous["reconciliation"] == "pending" and ambiguous["reserved_shares"] == 1000
