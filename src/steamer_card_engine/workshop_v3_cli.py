"""Issue bounded JSON requests to the local workshop v3 author or operator API."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from .workshop_v3_api import PREFIX
from .workshop_v3_auth import MAX_BODY_BYTES, valid_identifier

REQUESTS = {
    "activity": ("GET", "/activity", False), "work-begin": ("POST", "/activity", False),
    "work-pulse": ("POST", "/activity/{}/pulse", True), "work-close": ("POST", "/activity/{}/close", True),
    "catalog": ("GET", "/catalog", False), "compile": ("POST", "/compile", False),
    "dry-run": ("POST", "/dry-run", False), "propose": ("POST", "/proposals", False),
    "archive": ("POST", "/proposals/archive", False),
    "profiles": ("GET", "/profiles", False), "save-profile": ("PUT", "/profiles/{}", True),
    "preflight": ("POST", "/preflight", False), "start": ("POST", "/runs", False),
    "runs": ("GET", "/runs", False), "run": ("GET", "/runs/{}", True),
    "preview-control": ("POST", "/runs/{}/control-preview", True),
    "control": ("POST", "/runs/{}/control", True),
    "import-preview": ("POST", "/import/preview", False), "import": ("POST", "/import", False),
    "research": ("POST", "/research", False), "diagnostics": ("GET", "/runs/{}/diagnostics", True),
    "shutdown-service": ("POST", "/service/shutdown", False),
}


def backup(source: Path, output: Path):
    """Copy an engine database consistently into a new file without its credentials."""
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        original.execute("SELECT 1 FROM v3_runs LIMIT 1").fetchone()
        with TemporaryDirectory(prefix=".steamer-backup-", dir=output.parent) as temporary:
            snapshot = Path(temporary) / "snapshot.sqlite3"
            with closing(sqlite3.connect(snapshot)) as destination:
                original.backup(destination)
                if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("backup integrity check failed")
            if os.name == "nt":
                snapshot.rename(output)
            else:
                os.link(snapshot, output)
    return {"status": "ok", "backup": str(output.resolve())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("STEAMER_V3_DATA", ".state/v3")))
    parser.add_argument("--port", type=int, default=int(os.environ.get("STEAMER_V3_PORT", 8000)))
    parser.add_argument("--role", choices=("author", "operator"), default="author")
    parser.add_argument("action", choices=(*REQUESTS, "backup"))
    parser.add_argument("--id")
    parser.add_argument("--work-id", help="Link compile, dry-run, propose or archive to an open author job")
    parser.add_argument("--title", help="Public short label for work-begin")
    parser.add_argument("--outcome", choices=("finished", "cancelled", "failed"), help="Outcome for work-close")
    parser.add_argument("--input", type=Path, help="Read JSON from this file instead of stdin")
    parser.add_argument("--output", type=Path, help="New SQLite file for backup")
    arguments = parser.parse_args(argv)
    if arguments.action == "backup":
        if arguments.output is None:
            parser.error("backup requires --output")
        try:
            result = backup(arguments.data_dir / "workshop-v3.sqlite3", arguments.output)
        except (OSError, sqlite3.Error, ValueError) as error:
            print(json.dumps({"detail": str(error)}, ensure_ascii=True))
            return 1
        print(json.dumps(result, ensure_ascii=True))
        return 0
    method, route, needs_id = REQUESTS[arguments.action]
    if not 1 <= arguments.port <= 65535:
        parser.error("port must be in 1..65535")
    if arguments.work_id is not None:
        if arguments.action not in ("compile", "dry-run", "propose", "archive") or not valid_identifier(arguments.work_id):
            parser.error("--work-id requires an author operation and a valid job identifier")
        route = "/activity/" + quote(arguments.work_id) + route
    if arguments.action == "work-begin" and not arguments.title:
        parser.error("work-begin requires --title")
    if arguments.action == "work-close" and not arguments.outcome:
        parser.error("work-close requires --outcome")
    if needs_id:
        if not valid_identifier(arguments.id):
            parser.error("this action requires a valid --id")
        route = route.format(quote(arguments.id))
    try:
        credential = (arguments.data_dir / f"{arguments.role}.token").read_text(encoding="ascii").strip()
        raw = None
        if arguments.action == "work-begin":
            raw = json.dumps({"title": arguments.title}).encode()
        elif arguments.action == "work-close":
            raw = json.dumps({"outcome": arguments.outcome}).encode()
        elif arguments.action in ("shutdown-service", "work-pulse"):
            raw = b"{}"
        elif method != "GET":
            if arguments.input:
                with arguments.input.open("rb") as handle:
                    raw = handle.read(MAX_BODY_BYTES + 1)
            else:
                raw = sys.stdin.buffer.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise ValueError("request exceeds the local input budget")
        request = Request(f"http://127.0.0.1:{arguments.port}{PREFIX}{route}", data=raw,
                          headers={"Authorization": f"Bearer {credential}", "Content-Type": "application/json"}, method=method)
        with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
            result = json.load(response)
        exit_code = 0
    except HTTPError as error:
        with closing(error):
            try:
                result = json.load(error)
            except ValueError:
                result = {"detail": f"本機服務回傳 HTTP {error.code}。"}
        exit_code = 1
    except (OSError, ValueError, URLError) as error:
        result = {"detail": str(error), "code": "LOCAL_SERVICE_UNAVAILABLE"}
        exit_code = 1
    print(json.dumps(result, ensure_ascii=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
