"""Discover, validate and publish Steamer drafts on an approved local connection."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .card_program import ProgramError
from .deck_composition import decode_composition
from .workshop_v3_api import PREFIX as LEGACY_PREFIX
from .workshop_v3_auth import MAX_BODY_BYTES, valid_identifier
from .workshop_v4_api import PREFIX
from .workshop_v4_contract import SUPPORTED_WRITES
from .workshop_v4_recovery import export_delta

OPERATIONS = ("health", "describe", "catalog", "lookup", "compile", "dry-run", "verify", "verify-batch", "request", "status", "publish", "cancel", "export-delta")
LEGACY_READS = {"catalog", "compile", "dry-run"}


def _input(path):
    if path is None:
        raw = sys.stdin.buffer.read(MAX_BODY_BYTES + 1)
    else:
        with path.open("rb") as handle:
            raw = handle.read(MAX_BODY_BYTES + 1)
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError("JSON exceeds the local request size limit")
    return decode_composition(raw)


def _send(port, prefix, route, credential=None, document=None):
    headers = {} if credential is None else {"Authorization": f"Bearer {credential}"}
    raw = None
    if document is not None:
        raw = json.dumps(document, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(raw) > MAX_BODY_BYTES:
            raise ValueError("JSON exceeds the local request size limit")
        headers["Content-Type"] = "application/json"
    request = Request(f"http://127.0.0.1:{port}{prefix}{route}", data=raw, headers=headers)
    with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
        return json.load(response)


def _dispatch(config, parser):
    action, port = config.action, config.port
    if config.offline:
        if action not in ("verify", "verify-batch") or config.legacy or config.credential:
            parser.error("--offline is only for verify or verify-batch without a connection")
        if action == "verify-batch":
            from .workshop_batch_verify import verify_document

            return verify_document(_input(config.input))
        from .workshop_v4_contract import deck_document
        from .workshop_verify import verify

        return verify(deck_document(_input(config.input), lambda *_: None))
    if action == "export-delta":
        if config.input is None or config.baseline is None or config.output is None:
            parser.error("export-delta requires --baseline, --input (V4 backup) and --output")
        return export_delta(config.baseline, config.input, config.output)
    if not 1 <= port <= 65535:
        parser.error("--port must be in 1..65535")
    if config.legacy and action not in LEGACY_READS:
        parser.error("--legacy supports catalog, compile and dry-run only")
    if action not in ("catalog", "lookup") and config.kind is not None:
        parser.error("--kind is for catalog and lookup")
    if action in ("lookup", "request", "status", "publish", "cancel") and not valid_identifier(config.id):
        parser.error("this operation requires --id")
    if action in ("request", "publish", "cancel") and not valid_identifier(config.workspace):
        parser.error("this operation requires --workspace from describe")
    if action == "request" and config.effect is None:
        parser.error("request requires --action")
    prefix = LEGACY_PREFIX if config.legacy else PREFIX
    if not config.legacy:
        health = _send(port, PREFIX, "/health")
        if health.get("service") != "steamer-workshop-v4" or health.get("protocol") != 4:
            raise ValueError("Selected port did not return V4 workshop identity")
        if action == "health":
            return health
    if config.credential is None:
        parser.error("provide --credential with the author connection file")
    with config.credential.open("r", encoding="utf-8-sig") as handle:
        credential = handle.read(130).strip()
    if not credential or len(credential) > 128 or not credential.isascii() or any(c.isspace() for c in credential):
        raise ValueError("Invalid author credential file")
    route = f"/{action}"
    document = None
    if action in ("compile", "dry-run", "verify", "verify-batch"):
        document = _input(config.input)
    elif action == "catalog" and not config.legacy:
        route += "?" + urlencode({"q": config.query, "kind": config.kind or "all",
                                   "offset": config.offset, "limit": config.limit})
    elif action == "lookup":
        if config.kind not in ("deck", "card", "preset"):
            parser.error("lookup requires --kind card, deck or preset")
        if config.kind != "card" and (config.version is None or config.version < 1):
            parser.error("lookup of a fixed deck or preset requires --version")
        route += f"/{config.kind}/{quote(config.id)}"
        if config.version is not None:
            route += "?" + urlencode({"version": config.version})
    elif action == "status":
        route = f"/requests/{quote(config.id)}"
    elif action in ("request", "publish", "cancel"):
        document = {"workspace_id": config.workspace, "request_id": config.id}
        if action == "request":
            route = "/requests"
            document |= {"action": config.effect, "document": _input(config.input), "base_version": config.base_version}
            if config.evidence_id:
                document["evidence_id"] = config.evidence_id
    return _send(port, prefix, route, credential, document)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=OPERATIONS)
    parser.add_argument("--port", type=int, default=os.environ.get("STEAMER_V4_PORT", "8040"))
    parser.add_argument("--credential", type=Path, help="Local file containing a single author credential")
    parser.add_argument("--offline", action="store_true", help="Verify a self-contained draft without a workshop")
    parser.add_argument("--legacy", action="store_true", help="V3 catalog or compatible draft validation only")
    parser.add_argument("--workspace", help="Expected workspace_id from describe")
    parser.add_argument("--id")
    parser.add_argument("--kind", choices=("all", "card", "deck", "preset"))
    parser.add_argument("--version", type=int)
    parser.add_argument("--query", default="")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--input", type=Path, help="UTF-8 draft file; reads stdin if omitted")
    parser.add_argument("--action", dest="effect", choices=SUPPORTED_WRITES, help="Requested effect for review")
    parser.add_argument("--base-version", type=int, help="Latest observed version when creating a new revision")
    parser.add_argument("--evidence-id", help="Matching engine-origin dry-run receipt")
    parser.add_argument("--baseline", type=Path, help="Pre-upgrade offline backup for export-delta")
    parser.add_argument("--output", type=Path, help="New JSON file for export-delta")
    config = parser.parse_args(argv)
    try:
        result = _dispatch(config, parser)
    except ProgramError as error:
        print(json.dumps(error.diagnostic(), ensure_ascii=True))
        return 1
    except HTTPError as error:
        with error:
            try:
                result = json.load(error)
            except ValueError:
                result = {"code": "HTTP_ERROR", "detail": f"本機工坊回傳 HTTP {error.code}。"}
        print(json.dumps(result, ensure_ascii=True))
        return 1
    except (OSError, ValueError, URLError, RecursionError, sqlite3.Error):
        print(json.dumps({"code": "LOCAL_SERVICE_UNAVAILABLE", "detail": "請核對工坊、憑證檔和輸入。"}, ensure_ascii=True))
        return 1
    print(json.dumps(result, ensure_ascii=True))
    if config.action in ("verify", "verify-batch") and result.get("verdict") != "passed":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
