"""Exercise the built workbench in isolated headless Edge sessions. No broker login."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
from unittest.mock import patch

import uvicorn

from steamer_card_engine.dashboard.api import create_app


FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
CHECKS = {
    "batch": "workshop-batch-verification-smoke",
    "smart": "workshop-smart-smoke",
    "console": "acceptance-console-smoke",
    "center": "workshop-acceptance-smoke",
}


@contextmanager
def serve(output: Path):
    # Never reuse the operator's workbench, browser profile, tokens or database.
    with (
        tempfile.TemporaryDirectory(dir=output, prefix="fixture-") as temp,
        socket.socket() as sock,
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        with patch.dict(
            os.environ,
            {
                "STEAMER_V3_PORT": str(port),
                "STEAMER_V3_SMOKE_DATA": temp,
                "STEAMER_V3_SMOKE_URL": f"http://127.0.0.1:{port}",
                "STEAMER_SMOKE_OUTPUT": str(output),
                "STEAMER_WORKSHOP_V4": "1",
                "STEAMER_ACCEPTANCE_LOGIN": "0",
            },
        ):
            app = create_app(
                workshop_database=Path(temp) / "temporary.sqlite3",
                workshop_v3_directory=Path(temp),
                workshop_v4_enabled=True,
            )
            ready = threading.Event()

            class LocalServer(uvicorn.Server):
                async def startup(self, sockets=None):
                    await super().startup(sockets=sockets)
                    ready.set()

            server = LocalServer(
                uvicorn.Config(
                    app, host="127.0.0.1", port=port, log_level="error", access_log=False
                )
            )

            def start():
                try:
                    server.run(sockets=[sock])
                finally:
                    ready.set()

            thread = threading.Thread(target=start, name="local-workbench")
            thread.start()
            try:
                ready.wait()
                if not server.started or not thread.is_alive():
                    raise RuntimeError("Unable to start the disposable workshop")
                yield
            finally:
                server.should_exit = True
                thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="New directory for screenshots and results"
    )
    parser.add_argument("--case", dest="checks", action="append", choices=CHECKS)
    args = parser.parse_args()
    if not (FRONTEND / "dist/index.html").is_file():
        parser.error("Build the workbench first")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    codes = {}
    for key in dict.fromkeys(args.checks or CHECKS):
        with serve(output):
            run = subprocess.run(
                ["node", "scripts/" + CHECKS[key] + ".mjs"],
                cwd=FRONTEND,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        (output / (key + ".txt")).write_text(run.stdout + run.stderr, encoding="utf-8")
        codes[key] = run.returncode
        print(key, run.returncode, flush=True)
    (output / "ui.json").write_text(json.dumps(codes, indent=2), encoding="utf-8")
    return int(any(codes.values()))


if __name__ == "__main__":
    raise SystemExit(main())
