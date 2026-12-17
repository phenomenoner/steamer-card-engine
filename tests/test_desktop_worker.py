"""Exercise the desktop's persistent stdin/stdout protocol using the installed project venv."""

import json
import os
import subprocess
import sys

import pytest

from steamer_card_engine.demo_workbench import MAX_FRAME_BYTES, replay_demo


PARAMETERS = {"symbol": "DEMO_A", "take_profit": "105", "stop_loss": "97", "lots": 2}
LAUNCH_ID = "a-b-c"


def frame(request_id, parameters, launch_id=LAUNCH_ID):
    return json.dumps({"launch_id": launch_id, "id": request_id, "parameters": parameters}).encode() + b"\n"


def execute(frames):
    process = subprocess.run(
        [sys.executable, "-I", "-B", "-u", "-m", "steamer_card_engine.demo_workbench", "--worker"],
        input=frames, capture_output=True, timeout=10,
        env={**os.environ, "STEAMER_WORKER_LAUNCH_ID": LAUNCH_ID},
    )
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    ready = replies.pop(0)
    assert ready.pop("pid") > 0
    assert ready == {
        "protocol": "steamer-desktop", "version": 2, "worker": "steamer_card_engine.demo_workbench",
        "capabilities": ["synthetic.offline_replay"], "launch_id": LAUNCH_ID,
    }
    return process.returncode, replies


def test_worker_keeps_serving_after_rejected_parameters_until_eof():
    inputs = [PARAMETERS, {**PARAMETERS, "stop_loss": "110"}, {**PARAMETERS, "lots": 3}]
    code, replies = execute(b"".join(frame(i, data) for i, data in enumerate(inputs, 1)))
    assert code == 0
    assert replies == [
        {"launch_id": LAUNCH_ID, "id": i, "result": replay_demo(json.dumps(data).encode())}
        for i, data in enumerate(inputs, 1)
    ]
    assert replies[0]["result"]["cash"] == "103000"
    assert replies[1]["result"]["status"] == "input_error"
    assert replies[2]["result"]["counts"]["risk_denied"] == 1


@pytest.mark.parametrize("bad", [
    b"{\n", b" " * MAX_FRAME_BYTES + b"\n", frame(2, PARAMETERS).rstrip(b"\n"),
    frame(True, PARAMETERS), frame(1, PARAMETERS), frame(3, PARAMETERS),
    frame(2, PARAMETERS, launch_id="a-b-1"),
])
def test_broken_or_repeated_frame_ends_worker_without_evaluating_tail(bad):
    code, replies = execute(frame(1, PARAMETERS) + bad + frame(2, PARAMETERS))
    assert code == 2
    assert [reply["id"] for reply in replies] == [1]
