"""Export and inspect a read-only, versioned snapshot of a synthetic paper journal."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
from sqlite3 import Error as DatabaseError
from .artifacts import write_new_json
from .card_program import ProgramError, choice, digest, identifier, integer, price, table
from .paper_status import PaperStatusSource, read_paper_status


SCHEMA = "steamer-paper-snapshot/v1"
STATUS_FIELDS = (
    "journal_account journal_generation journal_events writer_lease mode origin plan_id "
    "scenario_id positions cash orders broker_mutations"
)
STATES = ("working", "partially_filled", "filled", "unknown", "rejected", "canceled")


def _status(value: object) -> dict:
    data = table(value, "status", STATUS_FIELDS)
    identifier(data["journal_account"], "status.journal_account")
    identifier(data["scenario_id"], "status.scenario_id")
    integer(data["journal_generation"], "status.journal_generation", 1, 2**63 - 1)
    integer(data["journal_events"], "status.journal_events", 0, 2**63 - 1)
    integer(data["broker_mutations"], "status.broker_mutations", 0, 0)
    choice(data["mode"], "status.mode", "offline_paper")
    choice(data["origin"], "status.origin", "synthetic")
    choice(data["writer_lease"], "status.writer_lease", "active", "released", "expired")
    if not isinstance(data["plan_id"], str) or not re.fullmatch(r"[a-f0-9]{64}", data["plan_id"]):
        raise ProgramError("INVALID_PLAN_ID", "status.plan_id", "Expected the plan SHA-256")
    if not isinstance(data["cash"], str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", data["cash"]):
        raise ProgramError("INVALID_PAPER_CASH", "status.cash", "Expected nonnegative cash")
    if not isinstance(data["positions"], dict) or not isinstance(data["orders"], list):
        raise ProgramError("INVALID_PAPER_STATUS", "status", "Expected positions and orders")
    for symbol, shares in data["positions"].items():
        identifier(symbol, "status.positions")
        integer(shares, f"status.positions.{symbol}", 0, 2**63 - 1)
    seen = set()
    for index, value in enumerate(data["orders"]):
        path = f"status.orders[{index}]"
        order = table(value, path, "order_id card_id symbol side limit_price remaining_shares state")
        code = identifier(order["order_id"], f"{path}.order_id")
        if code in seen:
            raise ProgramError("DUPLICATE_PAPER_ORDER", f"{path}.order_id", "Order ID is repeated")
        seen.add(code)
        identifier(order["card_id"], f"{path}.card_id")
        identifier(order["symbol"], f"{path}.symbol")
        choice(order["side"], f"{path}.side", "buy", "sell")
        choice(order["state"], f"{path}.state", *STATES)
        price(order["limit_price"], f"{path}.limit_price")
        integer(order["remaining_shares"], f"{path}.remaining_shares", 0, 2**63 - 1)
    return data


def snapshot(status: object) -> dict:
    content = {"schema": SCHEMA, "status": deepcopy(_status(status))}
    return {**content, "snapshot_hash": digest(content)}


def read_snapshot(raw: object) -> tuple[dict, bool]:
    if isinstance(raw, dict) and "schema" not in raw:
        return snapshot(raw), True
    envelope = table(raw, "snapshot", "schema status snapshot_hash")
    choice(envelope["schema"], "snapshot.schema", SCHEMA)
    document = snapshot(envelope["status"])
    if document["snapshot_hash"] != envelope["snapshot_hash"]:
        raise ProgramError("SNAPSHOT_HASH_MISMATCH", "snapshot.snapshot_hash",
                           "Snapshot content differs from its saved fingerprint")
    return document, False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="export a verified CLI journal snapshot to a new file")
    for option in ("journal", "plan", "target", "scenario", "out"):
        export.add_argument(f"--{option}", required=True, type=Path)
    export.add_argument("--account", required=True)
    inspect = commands.add_parser("inspect", help="verify a snapshot or read legacy paper status JSON")
    inspect.add_argument("file", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "export":
            source = PaperStatusSource(args.journal, args.account, args.plan, args.target, args.scenario)
            document = snapshot(read_paper_status(source))
            write_new_json(args.out, document)
            result = {"snapshot_hash": document["snapshot_hash"], "file": args.out.name}
        else:
            document, legacy = read_snapshot(json.loads(args.file.read_text(encoding="utf-8-sig")))
            result = {"snapshot": document, "legacy_status": legacy}
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    except ProgramError as error:
        print(json.dumps({"diagnostics": [error.diagnostic()]}))
        return 3
    except (OSError, DatabaseError, ValueError) as error:
        parser.exit(2, f"paper-snapshot: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
