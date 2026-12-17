"""Observe one synthetic Taiwan send, in-place price amendment or cancel per case."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from .card_program import ProgramError, choice, identifier, table
from .paper_authority import Context, PaperAuthority, _time
from .reconcile_reports import _optional_id, _order_result, _rows


def _case(row, fixture, context):
    case = table(row, "case", "id action client_key original_id owners other_pending transport "
                 "returned_id batches", "new_limit")
    op_id = identifier(case["id"], "operation.id")
    action = choice(case["action"], "action", "send", "replace", "cancel")
    key = _optional_id(case["client_key"], "client_key")
    original = _optional_id(case["original_id"], "original_id")
    returned = _optional_id(case["returned_id"], "returned_id")
    transport = choice(case["transport"], "transport", "before_dispatch", "interrupted", "returned")
    if returned and (action != "send" or transport != "returned"):
        raise ValueError("Only a returned send can provide a directly bound order ID")
    if (action == "send") != (original is None) or (action == "replace") != ("new_limit" in case):
        raise ValueError("Invalid original order or replacement terms for this action")

    gate = PaperAuthority(context, fixture["ttl_ms"])
    request = fixture["request"]
    at, confirmed_at = _time(fixture["preview_at"]), _time(fixture["confirm_at"])
    ticket = gate.preview(request, at)
    order = gate.confirm(ticket.id, context.operator, confirmed_at)
    scope = {"account": order["account"], "generation": order["generation"],
             "trade_date": context.trade_date.isoformat(), "market": context.market,
             "session": context.session}
    owners = defaultdict(list)
    for owner in _rows(case["owners"], "owners"):
        table(owner, "owner", "intent_id order_id")
        owners[identifier(owner["order_id"], "owner.order_id")].append(
            identifier(owner["intent_id"], "owner.intent_id"))
    original_known = original is not None and owners[original] == [request["id"]]
    reasons = set()
    if action != "send" and not original_known:
        reasons.add("original_order_ambiguous")
    replacement = None
    if action == "replace" and original_known:
        amendment = gate.preview({**request, "id": op_id, "limit": case["new_limit"]}, confirmed_at)
        replacement = gate.confirm(amendment.id, context.operator, confirmed_at)["limit_price"]
    attempted = not reasons and transport != "before_dispatch"
    if returned and owners[returned] and owners[returned] != [request["id"]]:
        reasons.add("original_order_ambiguous")
        returned = None
    pending = [dict(action=action, client_key=key, order_id=original or returned)]
    for other in _rows(case["other_pending"], "other_pending"):
        table(other, "other_pending", "action client_key order_id")
        pending.append({"action": choice(other["action"], "action", "send", "replace", "cancel"),
                        "client_key": _optional_id(other["client_key"], "client_key"),
                        "order_id": _optional_id(other["order_id"], "order_id")})

    acks, executions = set(), []
    ignored = 0
    for batch in _rows(case["batches"], "batches"):
        table(batch, "batch", "scope acknowledgments executions")
        actual = table(batch["scope"], "scope", "account generation trade_date market session")
        if any(type(actual[k]) is not type(v) or actual[k] != v for k, v in scope.items()):
            ignored += 1
            continue
        executions.extend(_rows(batch["executions"], "executions"))
        for ack in _rows(batch["acknowledgments"], "acknowledgments"):
            table(ack, "acknowledgment", "action client_key order_id status")
            if not attempted or ack["action"] != action:
                continue
            ack_key = _optional_id(ack["client_key"], "acknowledgment.client_key")
            ack_id = _optional_id(ack["order_id"], "acknowledgment.order_id")
            status = choice(ack["status"], "status", "accepted", "rejected")
            field, evidence = ("client_key", ack_key) if ack_key else ("order_id", ack_id)
            if not evidence or pending[0][field] != evidence:
                continue
            if sum(p["action"] == action and p[field] == evidence for p in pending) != 1:
                reasons.add("ambiguous_acknowledgment")
                continue
            bound_id = original or returned
            if (bound_id and ack_id != bound_id) or (status == "accepted" and not ack_id):
                reasons.add("acknowledgment_order_mismatch")
                continue
            if ack_id and owners[ack_id] and owners[ack_id] != [request["id"]]:
                reasons.add("original_order_ambiguous")
                continue
            acks.add((status, ack_id))
    status = None
    bound = original if original_known else None
    if attempted and returned:
        bound = returned
    if attempted:
        linked_ids = {linked for _, linked in acks if linked}
        if bound is None and len(linked_ids) == 1 and not reasons:
            bound = next(iter(linked_ids))
        if len(acks) > 1:
            reasons.add("contradictory_acknowledgments")
        elif not acks:
            reasons.add("missing_acknowledgment")
        elif not reasons:
            status, _ = acks.pop()
    # A confirmed fill can survive an unconfirmed cancel or amendment.
    matched = []
    for fill in executions:
        table(fill, "execution", "order_id", "execution_id quantity_shares price")
        if bound and fill["order_id"] == bound:
            matched.append(fill)
    shares = order["quantity_shares"]
    ledger = _order_result({"requested_shares": shares}, [], matched, False)
    reasons.update(reason for reason in ledger["reasons"] if reason != "no_confirmed_order_report")
    filled = ledger["filled_shares"]
    if filled and action == "send" and status == "rejected":
        reasons.add("rejection_conflicts_with_execution")
    remaining = shares - filled
    reserve = remaining
    effective_limit = order["limit_price"]
    if reasons:
        state = "unknown"
    elif action == "send" and not attempted:
        state, reserve = "not_sent", 0
    elif action == "send" and status == "rejected":
        state, reserve = "rejected", 0
    elif action == "cancel" and status == "accepted":
        state, reserve = ("filled" if remaining == 0 else "canceled"), 0
    elif not remaining:
        state = "filled"
    else:
        state = "partially_filled" if filled else "working"
    if action == "replace" and status == "accepted" and not reasons:
        effective_limit = replacement
    return {
        "id": op_id, "action": action, "transport": transport, "request_attempts": int(attempted),
        "acknowledgment": status, "order_id": bound, "state": state, "filled_shares": filled,
        "remaining_shares": remaining, "reserved_shares": reserve,
        "last_confirmed_limit": effective_limit if (original_known or status == "accepted") else None,
        "requested_limit": replacement if action == "replace" else None,
        "reconciliation": "pending" if reasons else "observed", "reasons": sorted(reasons),
        "ignored_batches": ignored, "unmatched_executions": len(executions) - len(matched),
    }


def replay(value):
    fixture = table(value, "fixture", "schema origin context ttl_ms preview_at confirm_at request cases")
    choice(fixture["schema"], "schema", "steamer-paper-operations/v1")
    choice(fixture["origin"], "origin", "synthetic")
    context = Context.read(fixture["context"])
    cases = [_case(row, fixture, context) for row in _rows(fixture["cases"], "cases")]
    if len(cases) != len({case["id"] for case in cases}):
        raise ValueError("Expected unique local operation IDs")
    return {"schema": "steamer-paper-operation-result/v1", "origin": "synthetic",
            "mode": "offline_paper", "account": context.account, "cases": cases,
            "broker_mutations": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(replay(json.loads(args.fixture.read_bytes())), sort_keys=True))
    except ProgramError as error:
        parser.exit(2, f"{error.code} {error.path}: {error.message}\n")
    except (OSError, TypeError, ValueError) as error:
        parser.exit(2, f"Invalid synthetic paper operation: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
