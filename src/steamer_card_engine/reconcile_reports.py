"""Rebuild a local synthetic stock ledger from scoped, normalized report snapshots."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path

from .card_program import ProgramError, choice, identifier, integer, price, table
from .taiwan_market import BOARD_LOT, INTRADAY_ODD_LOT


def _scope(value: dict) -> tuple:
    fields = table(value, "scope", "account market session trade_date generation")
    return (
        identifier(fields["account"], "scope.account"), identifier(fields["market"], "scope.market"),
        identifier(fields["session"], "scope.session"), date.fromisoformat(fields["trade_date"]),
        integer(fields["generation"], "scope.generation"),
    )


def _rows(value: object, path: str) -> list:
    if not isinstance(value, list):
        raise ProgramError("EXPECTED_ROWS", path, "Expected an array of records")
    return value


def _optional_id(value: object, path: str) -> str | None:
    return None if value in (None, "") else identifier(value, path)


def _order_result(order: dict, order_rows: list, executions: list, ambiguous: bool) -> dict:
    requested = order["requested_shares"]
    reasons = set()
    if ambiguous:
        reasons.add("ambiguous_order_id")
    working = set()
    for row in order_rows:
        table(row, "order_report", "order_id", "status quantity_shares")
        status = row.get("status")
        if status in (None, "", "pending", "unknown"):
            reasons.add("unresolved_order_status")
            continue
        choice(status, "order_report.status", "working")
        if row.get("quantity_shares") in (None, ""):
            reasons.add("missing_order_quantity")
        else:
            working.add(integer(row["quantity_shares"], "order_report.quantity_shares",
                                1, 1_000_000_000))
    commissioned = None
    if working == {requested}:
        commissioned = requested
    elif working:
        reasons.add("conflicting_order_quantity")
    else:
        reasons.add("no_confirmed_order_report")

    # Execution IDs are scoped to one order. Conflicting copies are withheld as a group
    # so the order of arrival cannot choose the amount applied to the position.
    fills = defaultdict(set)
    incomplete_ids = set()
    for row in executions:
        table(row, "execution", "order_id", "quantity_shares price execution_id")
        key = _optional_id(row.get("execution_id"), "execution.execution_id")
        if key is None:
            reasons.add("missing_execution_id")
            continue
        if row.get("quantity_shares") in (None, "") or row.get("price") in (None, ""):
            reasons.add("incomplete_execution")
            incomplete_ids.add(key)
            continue
        facts = (integer(row["quantity_shares"], "execution.quantity_shares", 1, 1_000_000_000),
                 price(row["price"], "execution.price"))
        fills[key].add(facts)
    filled = 0
    for execution_id, facts in fills.items():
        if len(facts) != 1:
            reasons.add("conflicting_execution")
        elif execution_id not in incomplete_ids:
            quantity, _ = next(iter(facts))
            filled += quantity
    if filled > requested:
        reasons.add("execution_total_exceeds_order")
        filled = 0
    remaining = requested - filled
    if reasons:
        state = "unknown"
    elif remaining == 0:
        state = "filled"
    else:
        state = "partially_filled" if filled else "working"
    return {
        **order, "commissioned_shares": commissioned, "filled_shares": filled,
        "remaining_shares": remaining, "reserved_shares": remaining, "state": state,
        "reconciliation": "pending" if reasons else "matched", "reasons": sorted(reasons),
    }


def reconcile(value: dict) -> dict:
    """Opening positions precede all supplied executions. Every normalized quantity is shares."""
    fixture = table(value, "fixture", "schema origin scope opening_positions in_flight batches")
    choice(fixture["schema"], "schema", "steamer-synthetic-reports/v1")
    choice(fixture["origin"], "origin", "synthetic")
    scope = _scope(fixture["scope"])
    choice(scope[1], "scope.market", "TW")
    choice(scope[2], "scope.session", BOARD_LOT, INTRADAY_ODD_LOT)
    if not isinstance(fixture["opening_positions"], dict):
        raise ProgramError("INVALID_POSITIONS", "opening_positions", "Expected positions by symbol")
    positions = {identifier(symbol, "symbol"): integer(shares, "position.shares", 0, 1_000_000_000)
                 for symbol, shares in fixture["opening_positions"].items()}

    orders = []
    intents = set()
    owners = Counter()
    for row in _rows(fixture["in_flight"], "in_flight"):
        table(row, "in_flight", "intent_id symbol side requested_shares", "order_id")
        intent = identifier(row["intent_id"], "in_flight.intent_id")
        if intent in intents:
            raise ProgramError("DUPLICATE_INTENT", "in_flight.intent_id", "Duplicate local intent")
        intents.add(intent)
        order_id = _optional_id(row.get("order_id"), "in_flight.order_id")
        owners[order_id] += 1
        orders.append({
            "intent_id": intent, "order_id": order_id,
            "symbol": identifier(row["symbol"], "in_flight.symbol"),
            "side": choice(row["side"], "in_flight.side", "buy", "sell"),
            "requested_shares": integer(row["requested_shares"], "in_flight.requested_shares",
                                        1, 1_000_000_000),
        })

    order_reports, executions = defaultdict(list), defaultdict(list)
    ignored_batches = unattributed = 0
    for batch in _rows(fixture["batches"], "batches"):
        table(batch, "batch", "scope orders executions")
        if _scope(batch["scope"]) != scope:
            ignored_batches += 1
            continue
        for field, grouped in (("orders", order_reports), ("executions", executions)):
            for report in _rows(batch[field], field):
                if not isinstance(report, dict):
                    raise ProgramError("INVALID_REPORT", field, "Expected a report object")
                order_id = _optional_id(report.get("order_id"), "report.order_id")
                if order_id is None or owners[order_id] != 1:
                    unattributed += 1
                else:
                    grouped[order_id].append(report)

    results = []
    for order in orders:
        key = order["order_id"]
        result = _order_result(order, order_reports[key], executions[key],
                               ambiguous=key is not None and owners[key] > 1)
        symbol = order["symbol"]
        delta = result["filled_shares"] * (1 if order["side"] == "buy" else -1)
        positions[symbol] = positions.get(symbol, 0) + delta
        results.append(result)
    position_conflicts = [symbol for symbol, shares in sorted(positions.items()) if shares < 0]
    pending = (bool(unattributed or position_conflicts)
               or any(row["reconciliation"] == "pending" for row in results))
    return {
        "origin": "synthetic", "mode": "offline_paper", "scope": dict(fixture["scope"]),
        "reconciliation": "pending" if pending else "matched", "positions": positions,
        "orders": results, "ignored_batches": ignored_batches, "unattributed_reports": unattributed,
        "position_conflicts": position_conflicts,
        "broker_mutations": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path, help="Synthetic report snapshot JSON")
    args = parser.parse_args()
    try:
        result = reconcile(json.loads(args.fixture.read_text(encoding="utf-8-sig")))
    except ProgramError as error:
        parser.exit(2, f"{error.code} {error.path}: {error.message}\n")
    except (OSError, TypeError, ValueError, RecursionError) as error:
        parser.exit(2, f"Invalid fixture: {error}\n")
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
