"""Bounded, synthetic single-card replay shared by HTTP and local desktop."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys

from .card_program import ProgramError, choice, compile_plan, table
from .offline_replay import evaluate


MAX_REQUEST_BYTES = 4096
MAX_FRAME_BYTES = MAX_REQUEST_BYTES + 128
MAX_RESULT_BYTES = 256 * 1024


def error_response(message: str) -> dict:
    return {"status": "input_error", "detail": message}


def replay_demo(request_body: bytes, *, repo: Path | None = None) -> dict:
    if len(request_body) > MAX_REQUEST_BYTES:
        return error_response("Demo request exceeds 4096 bytes")
    try:
        data = json.loads(request_body.decode("utf-8"))
        request = table(data, "request", "symbol take_profit stop_loss lots")
        choice(request["symbol"], "request.symbol", "DEMO_A")
        parameters = {key: request[key] for key in ("take_profit", "stop_loss", "lots")}
        root = repo or Path(__file__).resolve().parents[2]
        examples = root / "examples" / "offline"
        artifact = compile_plan(card=examples / "tw-oco.toml",
                                bindings={"position_symbol": request["symbol"]},
                                parameters=parameters)
        target = json.loads((examples / "tw-fixture-v1.json").read_text(encoding="utf-8"))
        scenario = json.loads((examples / "tw-oco-exit.json").read_text(encoding="utf-8"))
        scenario.pop("expected", None)
        result = evaluate(artifact, target, scenario)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        return error_response("Expected one UTF-8 JSON request")
    except ProgramError as error:
        return {**error_response(error.message), "diagnostics": [error.diagnostic()]}
    except OSError:
        return error_response("Synthetic demo files are unavailable in this checkout")
    return {
        **result,
        "card_version": artifact["plan"]["cards"][0]["version"],
        "parameters": request,
        "input_events": scenario["events"],
    }


def main() -> int:
    if sys.argv[1:] == ["--worker"]:
        return run_worker()
    result = replay_demo(sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1))
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0 if result["status"] == "ok" else 2


def run_worker() -> int:
    """Serve one synthetic request at a time until the owning desktop closes its pipe."""
    launch_id = os.environ.get("STEAMER_WORKER_LAUNCH_ID", "")
    if not re.fullmatch(r"[0-9a-f]{1,8}-[0-9a-f]{1,32}-[0-9a-f]{1,16}", launch_id):
        return 2
    print(json.dumps({
        "protocol": "steamer-desktop", "version": 2, "worker": "steamer_card_engine.demo_workbench",
        "capabilities": ["synthetic.offline_replay"], "pid": os.getpid(), "launch_id": launch_id,
    }), flush=True)
    expected_id = 1
    while frame := sys.stdin.buffer.readline(MAX_FRAME_BYTES + 1):
        if len(frame) > MAX_FRAME_BYTES or not frame.endswith(b"\n"):
            return 2
        try:
            message = json.loads(frame.decode("utf-8"))
            if (not isinstance(message, dict) or set(message) != {"launch_id", "id", "parameters"}
                    or message["launch_id"] != launch_id
                    or type(message["id"]) is not int or message["id"] != expected_id):
                return 2
            body = json.dumps(message["parameters"], ensure_ascii=False, separators=(",", ":"),
                              allow_nan=False).encode("utf-8")
            result = replay_demo(body)
            response = json.dumps({"launch_id": launch_id, "id": expected_id, "result": result}, ensure_ascii=True,
                                  separators=(",", ":"), allow_nan=False)
        except (ValueError, RecursionError):
            return 2
        if len(response) + 1 > MAX_RESULT_BYTES:
            return 2
        # Write bytes to keep LF framing identical on Windows and Unix.
        sys.stdout.buffer.write(response.encode("ascii") + b"\n")
        sys.stdout.buffer.flush()
        expected_id += 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
