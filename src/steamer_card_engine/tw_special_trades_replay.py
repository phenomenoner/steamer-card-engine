"""Compare synthetic Taiwan account/product capabilities with attributable report legs."""

import argparse
from collections import defaultdict
from datetime import date
from decimal import Decimal
import json
from pathlib import Path

from .card_program import ProgramError, choice, identifier, integer, price, table
from .reconcile_reports import _order_result, _rows


# OrdClass is the account-report code. Event.order_cond is a separate nomenclature.
REPORT_CLASSES = {"0": "CASH", "7": "MARGIN_DayTrade", "8": "SHORT_DayTrade", "9": "CASH_SELLING"}
CLASSES = {
    "cash": {"B": {"CASH"}, "S": {"CASH"}},
    "cash_daytrade": {"B": {"CASH"}, "S": {"CASH_SELLING", "CASH"}},
    "margin": {"B": {"MARGIN"}, "S": {"MARGIN"}},
    "short": {"B": {"SHORT_SELLING"}, "S": {"SHORT_SELLING"}},
    "credit_daytrade": {"B": {"MARGIN_DayTrade"}, "S": {"SHORT_DayTrade"}},
}


def _leg(order_id, orders, executions, events, kind):
    reasons = set()
    conditions = set()
    side_quantities = set()
    for row in orders:
        table(row, "order_report", "OrderNo Side OrdClass Qty OrderFunc")
        if row["OrderFunc"] != "I":
            reasons.add("unsupported_order_operation")
            continue
        side_quantities.add((choice(row["Side"], "Side", "B", "S"), integer(row["Qty"], "Qty")))
    sides = {side for side, _ in side_quantities}
    for row in events:
        table(row, "event", "order_id action order_cond task status")
        if row["task"] == "NewOrder" and row["status"] == "Success":
            sides.add(choice(row["action"], "action", "B", "S"))
            conditions.add(identifier(row["order_cond"], "order_cond"))
    fills = []
    for row in executions:
        table(row, "execution", "OrderNo Side OrdClass MarketNo DealQty Price OrderFunc")
        if row["OrderFunc"] != "F":
            reasons.add("unsupported_execution_operation")
            continue
        sides.add(choice(row["Side"], "Side", "B", "S"))
        fills.append({"order_id": order_id, "execution_id": row["MarketNo"],
                      "quantity_shares": row["DealQty"], "price": row["Price"]})
    for row in [*orders, *executions]:
        code = row["OrdClass"]
        if code is None:
            continue
        if type(code) is int:
            code = str(code)
        if not isinstance(code, str) or code not in REPORT_CLASSES:
            reasons.add("unmapped_report_class")
        else:
            conditions.add(REPORT_CLASSES[code])
    if len(side_quantities) != 1 or len(sides) != 1:
        reasons.add("missing_or_conflicting_order")
    side = next(iter(sides)) if len(sides) == 1 else None
    condition = next(iter(conditions)) if len(conditions) == 1 else None
    if side is None or condition not in CLASSES[kind][side]:
        reasons.add("missing_or_conflicting_trade_class")
    filled = 0
    if not reasons:
        _, requested = next(iter(side_quantities))
        ledger = _order_result({"requested_shares": requested},
                               [{"order_id": order_id, "status": "working",
                                 "quantity_shares": requested}], fills, False)
        filled = ledger["filled_shares"]
        reasons.update(ledger["reasons"])
        if not fills:
            reasons.add("no_execution_evidence")
    return {"order_id": order_id, "side": side, "condition": condition,
            "confirmed_shares": filled, "reasons": sorted(reasons)}


def _capability(profiles, identity, kind):
    profile = profiles.get(identity, {})
    if not isinstance(profile, dict):
        raise ValueError("Expected a capability map")
    return choice(profile.get(kind, "unknown"), "capability", "eligible", "denied", "unknown")


def _review(case, fixture, claimed):
    table(case, "case", "id account symbol class order_ids generic_inventory_shares batches",
          "local_trigger")
    kind = choice(case["class"], "class", *CLASSES)
    account = identifier(case["account"], "account")
    symbol = identifier(case["symbol"], "symbol")
    scope = {"Account": account, "StockID": symbol, "BrokerId": fixture["broker"],
             "TradeDate": fixture["trade_date"]}
    account_cap = _capability(fixture["accounts"], account, kind)
    product_cap = _capability(fixture["products"], symbol, kind)
    agreement = choice(fixture["credit_offset_agreements"].get(account, "unknown"),
                       "credit_offset_agreement", "agreed", "declined", "unknown")
    inventory = integer(case["generic_inventory_shares"], "generic_inventory_shares", 0, 10**9)
    eligible = account_cap == product_cap == "eligible"
    trigger_met = None
    if "local_trigger" in case:
        trigger = table(case["local_trigger"], "local_trigger", "last_price at_or_above")
        trigger_met = (Decimal(price(trigger["last_price"], "last_price")) >=
                       Decimal(price(trigger["at_or_above"], "at_or_above")))
    stage = "paper_staged" if eligible else "capability_unavailable"
    if eligible and kind == "credit_daytrade" and agreement != "agreed":
        stage = "credit_offset_agreement_unavailable"
    elif eligible and trigger_met is False:
        stage = "waiting_for_local_trigger"

    grouped = {key: defaultdict(list) for key in ("orders", "events", "executions")}
    ignored = 0
    for batch in _rows(case["batches"], "batches"):
        table(batch, "batch", "scope orders events executions")
        if batch["scope"] != scope:
            ignored += 1
            continue
        for field, by_id in grouped.items():
            for row in _rows(batch[field], field):
                if not isinstance(row, dict):
                    raise ValueError("Expected a report object")
                key = row.get("order_id" if field == "events" else "OrderNo")
                by_id[key].append(row)
    legs = []
    for key in _rows(case["order_ids"], "order_ids"):
        key = identifier(key, "order_id")
        link = (account, symbol, key)
        if link in claimed:
            raise ValueError("One scoped order cannot be allocated to multiple legs")
        claimed.add(link)
        legs.append(_leg(key, grouped["orders"][key], grouped["executions"][key],
                         grouped["events"][key], kind))
    buys = sum(row["confirmed_shares"] for row in legs if row["side"] == "B")
    sells = sum(row["confirmed_shares"] for row in legs if row["side"] == "S")
    paired = kind in {"credit_daytrade", "cash_daytrade"}
    pairing_allowed = eligible and (kind != "credit_daytrade" or agreement == "agreed")
    offset = min(buys, sells) if paired and pairing_allowed else None
    unlinked = sum(len(rows) for by_id in grouped.values() for key, rows in by_id.items()
                   if key in (None, ""))
    credit_flow = None
    if kind in {"margin", "short"}:
        credit_flow = {
            "opening_trade_shares": buys if kind == "margin" else sells,
            "closing_trade_shares": sells if kind == "margin" else buys,
            "outstanding_balance_shares": None,
        }
    return {
        "id": identifier(case["id"], "id"), "class": kind, "scope": scope,
        "account_capability": account_cap, "product_capability": product_cap,
        "generic_inventory_shares": inventory, "local_trigger_met": trigger_met, "local_stage": stage,
        "legs": legs, "ignored_batches": ignored, "unlinked_reports": unlinked,
        "reported_buy_shares": buys,
        "reported_sell_shares": sells, "potential_offset_shares": offset,
        "ordinary_credit_flow": credit_flow,
        "unpaired_buy_shares": buys - offset if offset is not None else None,
        "unpaired_sell_shares": sells - offset if offset is not None else None,
        "credit_offset_agreement": agreement if kind == "credit_daytrade" else None,
        "report_evidence": "pending" if unlinked or not legs or any(leg["reasons"] for leg in legs)
        else "matched",
        "settlement_confirmation": "unavailable",
    }


def replay(fixture):
    table(fixture, "fixture", "schema origin quantity_unit broker trade_date accounts products "
          "credit_offset_agreements cases")
    choice(fixture["schema"], "schema", "steamer-tw-special-trades/v1")
    choice(fixture["origin"], "origin", "synthetic")
    choice(fixture["quantity_unit"], "quantity_unit", "synthetic_shares")
    identifier(fixture["broker"], "broker")
    date.fromisoformat(fixture["trade_date"])
    for key in ("accounts", "products", "credit_offset_agreements"):
        if not isinstance(fixture[key], dict):
            raise ValueError("Expected account and product capability maps")
    claimed = set()
    cases = [_review(case, fixture, claimed) for case in _rows(fixture["cases"], "cases")]
    guides = "https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/"
    return {"origin": "synthetic", "mode": "offline_paper", "cases": cases, "broker_mutations": 0,
            "quantity_unit": "synthetic_shares", "stage_source": "local_fixture",
            "field_sources": {key: guides + key for key in (
                "orderCreate", "eventObject", "accountOrderReport", "accountExecReport",
            )},
            "credit_offset_rule":
                "https://twse-regulation.twse.com.tw/TW/law/DOC01.aspx?FLCODE=FL007121&FLNO=70"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(replay(json.loads(args.fixture.read_bytes())), sort_keys=True))
    except ProgramError as error:
        parser.exit(2, f"{error.code} {error.path}: {error.message}\n")
    except (ValueError, OSError, TypeError) as error:
        parser.exit(2, f"Invalid synthetic fixture: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
