"""Stateless exercise on a synthetic account. Reconstruct each view from confirmed steps."""
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request


router = APIRouter()
FIXTURE = Path(__file__).resolve().parents[2] / "examples/offline/tw-paper-operator.json"
ACTIONS = ("stop", "reduce", "cancel", "flatten", "logout")


def initial_state(fixture: dict, scenario: str) -> dict:
    profile = fixture["profiles"][scenario]
    return {
        "running": True, "signed_in": True, "order_status": profile["order_status"],
        "open_shares": fixture["open_shares"], "position_shares": fixture["position_shares"],
        "cash_twd": fixture["cash_twd"],
    }


def blocked(state: dict, authority: str, action: str, lot_size: int) -> str | None:
    if authority != "paper":
        return "READ_ONLY"
    if not state["signed_in"]:
        return "LOGGED_OUT"
    if action == "stop":
        return None if state["running"] else "ALREADY_STOPPED"
    if state["order_status"] == "unknown":
        return "UNKNOWN_ORDER"
    if action in ("reduce", "cancel"):
        if state["order_status"] != "working":
            return "NO_OPEN_ORDER"
        if action == "reduce" and state["open_shares"] <= lot_size:
            return "MINIMUM_LOT"
        return None
    if state["running"]:
        return "STOP_FIRST"
    if state["open_shares"]:
        return "OPEN_ORDER"
    if action == "flatten" and not state["position_shares"]:
        return "NO_POSITION"
    return None


def advance(state: dict, action: str, fixture: dict) -> dict:
    if action == "stop":
        return {**state, "running": False}
    if action == "reduce":
        return {**state, "open_shares": state["open_shares"] - fixture["lot_size"]}
    if action == "cancel":
        return {**state, "order_status": "canceled", "open_shares": 0}
    if action == "flatten":
        proceeds = state["position_shares"] * fixture["fill_price_twd"]
        return {**state, "position_shares": 0, "cash_twd": state["cash_twd"] + proceeds}
    if action == "logout":
        return {**state, "signed_in": False}
    raise ValueError("Unsupported synthetic action")


def apply_confirmed(fixture: dict, data: dict) -> dict:
    if fixture.get("origin") != "synthetic":
        raise HTTPException(503, detail="FIXTURE_UNAVAILABLE")
    fields = {"fixture_id", "scenario", "history", "action", "confirmed_action"}
    if not isinstance(data, dict) or data.keys() != fields or data["fixture_id"] != fixture["id"]:
        raise HTTPException(422, detail="INVALID_REQUEST")
    scenario, history, action = data["scenario"], data["history"], data["action"]
    if (not isinstance(scenario, str) or scenario not in fixture["profiles"]
            or not isinstance(history, list) or len(history) > len(ACTIONS)
            or any(step not in ACTIONS for step in history) or action not in ACTIONS):
        raise HTTPException(422, detail="INVALID_REQUEST")
    if action != data["confirmed_action"]:
        raise HTTPException(409, detail="CONFIRMATION_MISMATCH")

    authority = fixture["profiles"][scenario]["authority"]
    state = initial_state(fixture, scenario)
    for previous in history:
        if blocked(state, authority, previous, fixture["lot_size"]):
            raise HTTPException(409, detail="INVALID_HISTORY")
        state = advance(state, previous, fixture)
    reason = blocked(state, authority, action, fixture["lot_size"])
    if reason:
        raise HTTPException(409, detail=reason)
    state = advance(state, action, fixture)
    unavailable = {step: code for step in ACTIONS
                   if (code := blocked(state, authority, step, fixture["lot_size"]))}
    return {"fixture_id": fixture["id"], "scenario": scenario, "origin": "synthetic",
            "mode": "offline_paper", "broker_mutations": 0, "history": [*history, action],
            "state": state, "blocked": unavailable}


@router.post("/api/offline/paper-operator/apply")
async def apply_paper_operator(request: Request) -> dict:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, detail="REQUEST_TOO_LARGE")
        body.extend(chunk)
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise HTTPException(400, detail="INVALID_REQUEST") from error
    try:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HTTPException(503, detail="FIXTURE_UNAVAILABLE") from error
    return apply_confirmed(fixture, data)
