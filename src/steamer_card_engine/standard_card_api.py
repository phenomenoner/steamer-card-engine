"""Evaluate a maintained synthetic scenario with form-supplied parameters."""
from __future__ import annotations

import json
from pathlib import Path
import re

from fastapi import APIRouter, HTTPException, Request

from .card_program import ProgramError, table
from .standard_cards import evaluate

router = APIRouter()
FIXTURE = Path(__file__).resolve().parents[2] / "examples/offline/tw-standard-cards.json"
MAX_BODY_BYTES = 4096
DECIMAL = re.compile(r"-?[0-9]{1,16}(?:\.[0-9]{1,8})?")


@router.post("/api/offline/standard-cards/evaluate")
async def evaluate_standard_card(request: Request) -> dict:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, detail="請求超過 4096 bytes。")
        body.extend(chunk)
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise HTTPException(400, detail="請傳送 UTF-8 JSON 物件。") from error
    try:
        catalog = json.loads(FIXTURE.read_text(encoding="utf-8"))
    except (ValueError, OSError) as error:
        raise HTTPException(503, detail="本機合成情境檔無法讀取。") from error
    try:
        table(data, "request", "scenario_id", "config")
        scenario = next((row for row in catalog["scenarios"] if row["id"] == data["scenario_id"]), None)
        if scenario is None:
            raise HTTPException(422, detail="找不到指定的合成情境。")
        kind = scenario["card"]
        fields = "threshold activation" if kind in {"TW-C06", "TW-C07"} else "threshold direction"
        if kind == "TW-C23":
            fields += " cooldown"
        changes = table(data.get("config", {}), "config", "", fields)
        for name in changes.keys() & {"threshold", "activation"}:
            value = changes[name]
            if not isinstance(value, str) or not DECIMAL.fullmatch(value):
                raise HTTPException(422, detail=f"{name} 需為十進位字串，最多 16 位整數及 8 位小數。")
        if "cooldown" in changes:
            cooldown = changes["cooldown"]
            if type(cooldown) is not int or not 0 <= cooldown <= 2**53 - 1:
                raise HTTPException(422, detail="冷卻秒數需為非負安全整數。")
        config = {**scenario["config"], **changes}
        result = evaluate({**scenario, "config": config})
    except ProgramError as error:
        raise HTTPException(422, detail=f"{error.path} · {error.message}") from error
    except ValueError as error:
        raise HTTPException(422, detail=str(error)) from error
    return {**result, "schema_version": catalog["schema_version"], "origin": catalog["origin"],
            "scenario_id": scenario["id"], "config": config}
