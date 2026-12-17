"""Review a saved synthetic paper ledger and optionally its matching local journal."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3

from .card_program import ProgramError
from .paper_snapshot import read_snapshot
from .paper_status import PaperStatusSource, read_paper_evidence


ORDER_EFFECTS = {"intent", "paper_order", "paper_fill", "paper_report", "risk_denied",
                 "unmatched_report"}


def review_snapshot(raw: object, source: PaperStatusSource | None = None) -> dict:
    document, legacy = read_snapshot(raw)
    if legacy:
        raise ProgramError("VERSIONED_SNAPSHOT_REQUIRED", "snapshot",
                           "Review requires a versioned snapshot with its saved fingerprint")
    status = document["status"]
    timeline = None
    submitted, filled = {}, {}
    if source is not None:
        observed, trace = read_paper_evidence(source)
        # The lease can expire after export without changing the committed ledger.
        for key in status:
            if key != "writer_lease" and status[key] != observed[key]:
                raise ProgramError("PAPER_REVIEW_EVIDENCE_MISMATCH", key,
                                   "The supplied journal does not match the saved ledger")
        timeline = [row for row in trace if row["kind"] in ORDER_EFFECTS]
        for row in timeline:
            if row["kind"] == "paper_order":
                submitted[row["order_id"]] = row["quantity_shares"]
            elif row["kind"] == "paper_fill":
                order_id = row["order_id"]
                filled[order_id] = filled.get(order_id, 0) + row["quantity_shares"]

    orders = []
    for order in status["orders"]:
        order_id = order["order_id"]
        if order["state"] == "unknown":
            reconciliation = "pending"
        elif timeline is None:
            reconciliation = "snapshot_state_only"
        else:
            reconciliation = "matched_to_paper_journal"
        orders.append({
            **order, "reconciliation": reconciliation, "submitted_shares": submitted.get(order_id),
            "filled_shares": filled.get(order_id, 0) if order_id in submitted else None,
        })
    return {
        "schema": "steamer-paper-review/v1",
        "snapshot_schema": document["schema"], "snapshot_hash": document["snapshot_hash"],
        **{key: value for key, value in status.items() if key != "orders"},
        "orders": orders, "timeline": timeline,
        "timeline_source": "verified_supplied_journal" if timeline is not None else None,
        "source_gaps": ["snapshot_has_no_event_fingerprint"] if timeline is not None else [
            "snapshot_has_no_order_intent_events", "snapshot_has_no_execution_events",
            "snapshot_has_no_submitted_or_filled_quantity",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True, help="Versioned paper snapshot JSON")
    evidence = parser.add_argument_group("optional verified journal evidence (supply all five)")
    evidence.add_argument("--account", help="Synthetic journal account")
    for field in ("journal", "plan", "target", "scenario"):
        evidence.add_argument("--" + field, type=Path)
    args = parser.parse_args()
    fields = (args.journal, args.account, args.plan, args.target, args.scenario)
    if any(item is not None for item in fields) and any(item is None for item in fields):
        parser.error("journal evidence requires --journal, --account, --plan, --target and --scenario")
    source = PaperStatusSource(*fields) if args.journal is not None else None
    try:
        raw = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
        result = review_snapshot(raw, source)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, allow_nan=False))
    except ProgramError as error:
        print(json.dumps({"diagnostics": [error.diagnostic()]}))
        return 3
    except (OSError, sqlite3.Error, ValueError, RecursionError) as error:
        parser.exit(2, f"paper-review: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
