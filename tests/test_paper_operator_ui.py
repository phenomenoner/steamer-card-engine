import json

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.paper_operator_api import ACTIONS, FIXTURE, apply_confirmed, blocked, initial_state


FIX = json.loads(FIXTURE.read_text(encoding="utf-8"))
ENDPOINT = "/api/offline/paper-operator/apply"


def command(action, history=(), scenario="paper", **changes):
    return {"fixture_id": FIX["id"], "scenario": scenario, "history": list(history),
            "action": action, "confirmed_action": action, **changes}


def test_previews_match_server_rules_for_all_fixture_profiles():
    for name, profile in FIX["profiles"].items():
        state = initial_state(FIX, name)
        assert profile["initial_blocks"] == {
            action: reason for action in ACTIONS
            if (reason := blocked(state, profile["authority"], action, FIX["lot_size"]))
        }


def test_fixture_origin_is_required_and_request_size_is_bounded():
    with pytest.raises(HTTPException) as error:
        apply_confirmed({**FIX, "origin": "unknown"}, command("cancel"))
    assert error.value.status_code == 503
    response = TestClient(create_app()).post(ENDPOINT, content=b" " * 4097)
    assert response.status_code == 413


def test_confirmed_actions_reconstruct_a_paper_account_with_no_broker_effects():
    client = TestClient(create_app())
    history = []
    for action, expected in [
        ("stop", {"running": False, "open_shares": 2000, "position_shares": 2000}),
        ("reduce", {"open_shares": 1000, "position_shares": 2000}),
        ("cancel", {"open_shares": 0, "order_status": "canceled", "position_shares": 2000}),
        ("flatten", {"cash_twd": 200000, "position_shares": 0}),
        ("logout", {"signed_in": False, "cash_twd": 200000}),
    ]:
        body = command(action, history)
        response = client.post(ENDPOINT, json=body)
        assert response.status_code == 200
        result = response.json()
        assert result == client.post(ENDPOINT, json=body).json()
        assert result["mode"] == "offline_paper" and result["origin"] == "synthetic"
        assert result["broker_mutations"] == 0 and result["history"] == history + [action]
        assert {k: result["state"][k] for k in expected} == expected
        history = result["history"]


@pytest.mark.parametrize(("body", "status", "reason"), [
    (command("reduce", scenario="unresolved"), 409, "UNKNOWN_ORDER"),
    (command("cancel", scenario="unresolved"), 409, "UNKNOWN_ORDER"),
    (command("flatten", ["stop"], scenario="unresolved"), 409, "UNKNOWN_ORDER"),
    (command("logout", ["stop"], scenario="unresolved"), 409, "UNKNOWN_ORDER"),
    (command("stop", scenario="observe"), 409, "READ_ONLY"),
    (command("reduce", ["reduce"]), 409, "MINIMUM_LOT"),
    (command("flatten", ["stop"]), 409, "OPEN_ORDER"),
    (command("stop", ["flatten"]), 409, "INVALID_HISTORY"),
    (command("logout", ["stop", "cancel", "logout"]), 409, "LOGGED_OUT"),
    (command("cancel", confirmed_action="stop"), 409, "CONFIRMATION_MISMATCH"),
    (command("cancel", account="another"), 422, "INVALID_REQUEST"),
    (command("cancel", scenario="live"), 422, "INVALID_REQUEST"),
])
def test_blocked_paper_actions(body, status, reason):
    response = TestClient(create_app()).post(ENDPOINT, json=body)
    assert response.status_code == status and response.json()["detail"] == reason


def test_stopping_unknown_keeps_reservation_and_logging_out_can_preserve_a_position():
    client = TestClient(create_app())
    stopped = client.post(ENDPOINT, json=command("stop", scenario="unresolved")).json()["state"]
    assert not stopped["running"] and stopped["order_status"] == "unknown"
    assert stopped["open_shares"] == stopped["position_shares"] == 2000
    logged_out = client.post(ENDPOINT, json=command("logout", ["stop", "cancel"])).json()["state"]
    assert not logged_out["signed_in"] and logged_out["position_shares"] == 2000
