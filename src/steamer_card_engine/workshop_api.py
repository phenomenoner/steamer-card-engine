"""Loopback Mission Control and local CLI entry points for workshop paper replay."""

import argparse
import json
import os
from pathlib import Path
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .card_program import ProgramError, choice, identifier, table
from .deck_composition import decode_composition
from .workshop_card_store import WorkshopCardStore
from .workshop_host_gate import external_gate, external_gates
from .workshop_operations import confirm_operation, effective_ledger, paused, preview_operation
from .workshop_plan import blueprint_graph, capability_check, capability_profiles, compile_graph, preview_card
from .workshop_replay import compile_deck, default_deck, replay
from .workshop_research import demo_bars, evaluate_bars
from .workshop_run_store import WorkshopRunStore
from .workshop_sources import SOURCES, dataset_for

router = APIRouter(prefix="/api/offline/workshop")
MAX_REQUEST_BYTES = 32_768


def configured_paths(source: str) -> tuple[Path, ...] | None:
    settings = [os.environ.get(key) for key in SOURCES[source][2]]
    if not all(settings):
        return None
    paths = tuple(Path(value) for value in settings)
    return paths if all(path.is_file() for path in paths) else None


@router.get("/capabilities")
def capabilities() -> JSONResponse:
    return JSONResponse({"marketProfiles": capability_profiles(), "externalGates": external_gates()},
                        headers={"Cache-Control": "no-store"})


@router.post("/capabilities/check")
async def workshop_check_capabilities(request: Request) -> JSONResponse:
    return await _execute(request, capability_check)


@router.post("/external-gates/check")
async def workshop_check_external_gate(request: Request) -> JSONResponse:
    def check(payload):
        item = table(payload, "gate", "action")
        return external_gate(item["action"])
    return await _execute(request, check)


@router.get("/sources")
def sources() -> JSONResponse:
    return JSONResponse([{"id": key, "title": title, "blueprints": allowed,
                          "available": configured_paths(key) is not None}
                         for key, (title, allowed, _) in SOURCES.items()],
                        headers={"Cache-Control": "no-store"})


def _replay_inputs(payload, paths: tuple[Path, ...] | None = None):
    request = table(payload, "request", "source decks")
    source = choice(request["source"], "source", *SOURCES)
    allowed = SOURCES[source][1]
    decks = table(request["decks"], "decks", "", " ".join(allowed))
    if not decks:
        raise ProgramError("NO_DECK", "decks", "請先啟用這個資料來源可執行的藍圖。")
    for key, deck in decks.items():
        compile_deck(key, deck)
    if paths is None:
        paths = configured_paths(source)
    if paths is None or len(paths) != len(SOURCES[source][2]):
        raise ProgramError("SOURCE_UNAVAILABLE", "source", "本機尚未配置此錄檔，或錄檔已移動。")
    return source, decks, paths


def _load_dataset(source, decks, paths):
    try:
        return dataset_for(source, decks, paths)
    except OSError as error:
        raise ProgramError("SOURCE_UNAVAILABLE", "source", "無法讀取本機錄檔。") from error
    except (KeyError, AttributeError, TypeError, UnicodeError, json.JSONDecodeError) as error:
        raise ProgramError("INVALID_CAPTURE", "source", "錄檔結構不符合 SuperPy Demo 的 JSONL 契約。") from error
    except ValueError as error:
        raise ProgramError("INVALID_CAPTURE", "source", str(error)) from error

def replay_request(payload, paths: tuple[Path, ...] | None = None):
    source, decks, paths = _replay_inputs(payload, paths)
    return replay(_load_dataset(source, decks, paths), decks, allowed=SOURCES[source][1])


def _database(request: Request) -> Path:
    database = request.app.state.workshop_database
    database.parent.mkdir(exist_ok=True, parents=True)
    return database


def _activate(store: WorkshopRunStore, payload) -> dict:
    item = table(payload, "activation", "requestId source decks")
    source, decks, paths = _replay_inputs({"source": item["source"], "decks": item["decks"]})
    plan_ids = {key: compile_graph(blueprint_graph(key, deck))["plan_id"] for key, deck in decks.items()}
    dataset = _load_dataset(source, decks, paths)
    return store.activate(item["requestId"], {"source": source, "decks": decks,
                                             "sourceHash": dataset.source_hash}, plan_ids)


def _replay_activation(store: WorkshopRunStore, activation_id: str, payload) -> dict:
    table(payload, "replay", "")
    activation = store.read(activation_id)
    if activation["status"] == "completed":
        return activation
    frozen = activation["request"]
    source, decks, paths = _replay_inputs({"source": frozen["source"], "decks": frozen["decks"]})
    dataset = _load_dataset(source, decks, paths)
    if dataset.source_hash != frozen["sourceHash"]:
        raise ProgramError("SOURCE_CHANGED", "source", "啟用後錄檔已變更。請核對來源後重新啟用。")
    result = replay(dataset, decks, allowed=SOURCES[source][1], entry_paused=paused(activation))
    return store.complete(activation_id, result, control_count=len(activation["controls"]))


def _confirm_control(store: WorkshopRunStore, activation_id: str, payload):
    confirmation = table(payload, "confirmation", "operation previewId")
    item = table(confirmation["operation"], "operation", "requestId action", "blueprint orderId limit")
    return store.control(activation_id, identifier(item["requestId"], "requestId"), confirmation, confirm_operation)



@router.get("/cards")
async def workshop_cards(request: Request) -> JSONResponse:
    if not request.app.state.workshop_database.is_file():
        return JSONResponse([], headers={"Cache-Control": "no-store"})
    try:
        result = await run_in_threadpool(lambda: WorkshopCardStore(_database(request)).list())
    except (sqlite3.Error, OSError):
        return _unavailable()
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/cards/preview")
async def workshop_card_preview(request: Request) -> JSONResponse:
    return await _execute(request, preview_card)


@router.post("/cards")
async def workshop_card_save(request: Request) -> JSONResponse:
    return await _execute(request, lambda payload: WorkshopCardStore(_database(request)).save(payload), persistent=True)


@router.post("/activations")
async def workshop_activate(request: Request) -> JSONResponse:
    return await _execute(request, lambda payload: _activate(WorkshopRunStore(_database(request)), payload), persistent=True)


@router.post("/activations/{activation_id}/replay")
async def workshop_run_activation(activation_id: str, request: Request) -> JSONResponse:
    return await _execute(request, lambda payload: _replay_activation(WorkshopRunStore(_database(request)), activation_id, payload),
                          persistent=True)


@router.post("/activations/{activation_id}/operations/preview")
async def workshop_preview_control(activation_id: str, request: Request) -> JSONResponse:
    def preview(payload):
        item = WorkshopRunStore(_database(request)).read(activation_id)
        return preview_operation(item, payload)
    return await _execute(request, preview, persistent=True)


@router.post("/activations/{activation_id}/operations/confirm")
async def workshop_confirm_control(activation_id: str, request: Request) -> JSONResponse:
    return await _execute(request, lambda payload: _confirm_control(WorkshopRunStore(_database(request)),
                                                                    activation_id, payload), persistent=True)


@router.get("/activations/{activation_id}/ledgers/{blueprint}")
async def workshop_ledger(activation_id: str, blueprint: str, request: Request) -> JSONResponse:
    def read():
        item = WorkshopRunStore(_database(request)).read(activation_id)
        return effective_ledger(item, blueprint)
    try:
        result = await run_in_threadpool(read)
        if result is None:
            raise ProgramError("NO_LEDGER", "blueprint", "目前尚無此組合的紙上帳本。")
    except ProgramError as error:
        return _diagnostic(error)
    except (sqlite3.Error, OSError):
        return _unavailable()
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/activations/{activation_id}")
async def workshop_read_activation(activation_id: str, request: Request) -> JSONResponse:
    try:
        result = await run_in_threadpool(lambda: WorkshopRunStore(_database(request)).read(activation_id))
    except ProgramError as error:
        return _diagnostic(error)
    except (sqlite3.Error, OSError):
        return _unavailable()
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/replay")
async def workshop_replay(request: Request) -> JSONResponse:
    return await _execute(request, replay_request)


def compile_request(payload):
    if isinstance(payload, dict) and "blueprint" in payload:
        request = table(payload, "request", "blueprint deck")
        return compile_graph(blueprint_graph(request["blueprint"], request["deck"]))
    return compile_graph(payload)


def research_request(payload):
    request = table(payload, "research", "blueprint deck source model", "ohlc")
    model = choice(request["model"], "research.model", "ticks", "ohlc")
    blueprint = choice(request["blueprint"], "research.blueprint", "conditions", "bubble", "depth")
    compiled = compile_request({"blueprint": blueprint, "deck": request["deck"]})
    if model == "ohlc":
        if request["source"] != "synthetic":
            raise ProgramError("INCOMPATIBLE_DATA", "research.source", "Demo 錄檔只支援逐筆回放。")
        report = evaluate_bars(compiled, request["ohlc"] if "ohlc" in request else demo_bars())
        return {"model": "ohlc", "source": "合成 K 棒", **report}
    if "ohlc" in request:
        raise ProgramError("INCOMPATIBLE_DATA", "research.ohlc", "逐筆模式需要逐筆來源。")
    result = replay_request({"source": request["source"], "decks": {blueprint: request["deck"]}})
    return {"model": "ticks", "source": result["source"]["title"], "plan_id": compiled["plan_id"],
            "input_fingerprint": result["source"]["sourceHash"], "report_fingerprint": result["replayId"],
            "assumptions": {"fill_policy": "逐筆紙上撮合", "portfolio": "各藍圖的紙上帳本"},
            "limitations": ["回放使用離線來源，結果為紙上試算。"],
            "results": result["frames"][-1]["runs"]}


@router.post("/research")
async def workshop_research(request: Request) -> JSONResponse:
    return await _execute(request, research_request)


@router.post("/compile")
async def workshop_compile(request: Request) -> JSONResponse:
    return await _execute(request, compile_request)


def _diagnostic(error: ProgramError) -> JSONResponse:
    status = 404 if error.code == "UNKNOWN_ACTIVATION" else 422
    return JSONResponse({"status": "invalid", "detail": error.message, "diagnostic": error.diagnostic()},
                        status_code=status, headers={"Cache-Control": "no-store"})


def _unavailable() -> JSONResponse:
    return JSONResponse({"status": "unavailable", "detail": "無法讀寫本機執行紀錄。請確認引擎的儲存位置。"},
                        status_code=503, headers={"Cache-Control": "no-store"})


async def _execute(request: Request, handler, *, persistent: bool = False) -> JSONResponse:
    if persistent and request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
        return JSONResponse({"detail": "本機紙上執行設定須使用 JSON。"}, status_code=415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_REQUEST_BYTES:
            return JSONResponse({"status": "invalid", "detail": "回放設定超過 32 KiB。"}, status_code=413)
        body.extend(chunk)
    try:
        parsed = decode_composition(bytes(body))
        result = await run_in_threadpool(handler, parsed)
    except ProgramError as error:
        return _diagnostic(error)
    except (sqlite3.Error, OSError):
        return _unavailable()
    except (UnicodeError, ValueError, RecursionError):
        return JSONResponse({"status": "invalid", "detail": "回放設定無法解析。"}, status_code=400)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=SOURCES, default="synthetic")
    parser.add_argument("--capture", type=Path, action="append", help="Repeat in setup-then-tape order for depth-demo.")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--decks", type=Path, help="JSON object of saved decks keyed by blueprint ID.")
    inputs.add_argument("--compile", type=Path, help="Validate and compile a workshop deck or blueprint.")
    parser.add_argument("--out", type=Path, help="Write a replay receipt to a new file.")
    args = parser.parse_args()
    if args.compile:
        try:
            result = compile_request(decode_composition(args.compile.read_bytes()))
        except (ProgramError, ValueError, OSError) as error:
            parser.exit(2, f"{error}\n")
        if args.out:
            with args.out.open("x", encoding="utf-8") as handle:
                json.dump(result, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        print(json.dumps(result, ensure_ascii=True))
        return
    allowed = SOURCES[args.source][1]
    decks = json.loads(args.decks.read_text(encoding="utf-8-sig")) if args.decks else {
        key: default_deck(key) for key in allowed
    }
    try:
        result = replay_request({"source": args.source, "decks": decks},
                                tuple(args.capture) if args.capture else None)
    except (ProgramError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    if args.out:
        with args.out.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    print(json.dumps({"source": result["source"], "replayId": result["replayId"],
                      "framesSeen": result["framesSeen"], "brokerMutations": result["brokerMutations"],
                      "blueprints": {run["template"]["id"]: run["lastOutcome"] for run in result["frames"][-1]["runs"]}},
                     ensure_ascii=True))


if __name__ == "__main__":
    main()
