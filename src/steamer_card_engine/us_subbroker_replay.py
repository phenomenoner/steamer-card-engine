"""Replay independent synthetic US equity buy requests against a fixture calendar and reports."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

from .card_program import ProgramError, choice, identifier, integer, price, table


def _sessions(rows: list) -> dict:
    sessions = {}
    for row in rows:
        table(row, "session", "date zone utc_offset_hours open close")
        day = date.fromisoformat(row["date"])
        zone = choice(row["zone"], "zone", "EST", "EDT")
        offset = -5 if zone == "EST" else -4
        if type(row["utc_offset_hours"]) is not int or row["utc_offset_hours"] != offset:
            raise ValueError("Fixture offset must match the declared EST or EDT session")
        start, end = (time.fromisoformat(row[key]) for key in ("open", "close"))
        if day in sessions or start.tzinfo or end.tzinfo or start >= end:
            raise ValueError("Expected one local opening and closing time per fixture date")
        sessions[day] = (timezone(timedelta(hours=offset)), start, end)
    return sessions


def _eligible_session(day: date, at: str, sessions: dict) -> bool:
    stamp = datetime.fromisoformat(at)
    if stamp.utcoffset() is None:
        raise ValueError("Request timestamps require an explicit offset")
    if day not in sessions:
        return False
    zone, start, end = sessions[day]
    local = stamp.astimezone(zone)
    return local.date() == day and start <= local.time() < end


def _executions(rows: list, scope: dict, order_id: str | None, requested: int,
                limit: Decimal) -> tuple[int, Decimal, int, set[str]]:
    groups = defaultdict(set)
    issues = set()
    ignored = 0
    for row in rows:
        table(row, "execution", "account generation trade_date symbol settlement_currency order_id "
              "execution_id shares price_usd")
        if (not order_id or row["order_id"] != order_id or
                any(row[k] != v or type(row[k]) is not type(v) for k, v in scope.items())):
            ignored += 1
            continue
        if row["execution_id"] in (None, ""):
            issues.add("missing_execution_id")
            continue
        key = identifier(row["execution_id"], "execution_id")
        groups[key].add((integer(row["shares"], "execution.shares"),
                         Decimal(price(row["price_usd"], "execution.price_usd"))))
    confirmed, gross = 0, Decimal(0)
    for facts in groups.values():
        if len(facts) != 1:
            issues.add("conflicting_execution")
            continue
        shares, execution_price = next(iter(facts))
        if execution_price > limit:
            issues.add("execution_above_buy_limit")
            continue
        confirmed += shares
        gross += execution_price * shares
    if confirmed > requested:
        issues.add("execution_quantity_exceeds_order")
        return 0, Decimal(0), ignored, issues
    return confirmed, gross, ignored, issues


def _case(value: dict, fixture: dict, sessions: dict) -> dict:
    case = table(value, "case", "intent_id trade_date at symbol shares limit_usd opening_shares "
                 "settlement_currency market_data request_result order_report executions")
    intent = identifier(case["intent_id"], "intent_id")
    symbol = identifier(case["symbol"], "symbol")
    day = date.fromisoformat(case["trade_date"])
    eligible = _eligible_session(day, case["at"], sessions)
    requested = integer(case["shares"], "shares")
    opening = integer(case["opening_shares"], "opening_shares", 0, 1_000_000_000)
    limit = Decimal(price(case["limit_usd"], "limit_usd"))
    currency = choice(case["settlement_currency"], "settlement_currency", "USD", "TWD")
    funds = table(fixture["settlement"].get(currency), "settlement", "buying_power units_per_usd")
    power = (Decimal(0) if funds["buying_power"] == "0"
             else Decimal(price(funds["buying_power"], "buying_power")))
    fx = Decimal(price(funds["units_per_usd"], "units_per_usd"))
    if currency == "USD" and fx != 1:
        raise ValueError("USD settlement requires one settlement unit per USD")
    data = choice(case["market_data"], "market_data", "eligible", "denied")
    outcome = choice(case["request_result"], "request_result", "accepted", "timeout")
    if not isinstance(case["executions"], list):
        raise ValueError("Expected a synthetic execution report array")
    reason = None
    if not eligible:
        reason = "outside_fixture_regular_session"
    elif data != "eligible":
        reason = "market_data_denied"
    elif requested * limit * fx > power:
        reason = "insufficient_settlement_buying_power"
    output = {
        "intent_id": intent, "symbol": symbol, "trade_date": case["trade_date"],
        "at": case["at"], "regular_session": eligible, "market_data": data,
        "trade_currency": "USD", "settlement_currency": currency, "units_per_usd": str(fx),
        "requested_shares": requested, "request_attempts": 0, "request_result": None,
        "order_id": None, "state": "denied", "reasons": [], "filled_shares": 0,
        "remaining_shares": None,
        "position_shares": opening, "reserved_settlement": "0", "spent_settlement": "0",
        "available_settlement": format(power, "f"), "ignored_executions": 0,
    }
    if reason:
        return {**output, "reasons": [reason]}

    scope = {"account": fixture["account"], "generation": fixture["generation"],
             "trade_date": case["trade_date"], "symbol": symbol, "settlement_currency": currency}
    order_id = None
    report = case["order_report"]
    if report is not None:
        table(report, "order_report", "account generation trade_date symbol settlement_currency "
              "intent_id order_id")
        if all(report[k] == v and type(report[k]) is type(v) for k, v in scope.items()):
            if report["intent_id"] == intent and report["order_id"] not in ("", None):
                order_id = identifier(report["order_id"], "order_report.order_id")
    filled, gross, ignored, issues = _executions(
        case["executions"], scope, order_id, requested, limit,
    )
    if order_id is None:
        issues.add("order_link_unconfirmed")
    if issues:
        state = "unknown"
    elif filled == requested:
        state = "filled"
    else:
        state = "partially_filled" if filled else "working"
    reserved = (requested - filled) * limit * fx
    spent = gross * fx
    return {
        **output, "request_attempts": 1, "request_result": outcome, "order_id": order_id,
        "state": state, "reasons": sorted(issues), "filled_shares": filled,
        "remaining_shares": requested - filled,
        "position_shares": opening + filled, "reserved_settlement": format(reserved, "f"),
        "spent_settlement": format(spent, "f"),
        "available_settlement": format(power - spent - reserved, "f"),
        "ignored_executions": ignored,
    }


def replay(value: dict) -> dict:
    fixture = table(value, "fixture", "schema origin market quantity_unit trade_currency account "
                    "generation sessions settlement cases")
    choice(fixture["schema"], "fixture.schema", "steamer-us-subbroker-replay/v1")
    choice(fixture["origin"], "origin", "synthetic")
    choice(fixture["market"], "market", "US")
    choice(fixture["trade_currency"], "trade_currency", "USD")
    choice(fixture["quantity_unit"], "quantity_unit", "shares")
    identifier(fixture["account"], "account")
    integer(fixture["generation"], "generation")
    if not isinstance(fixture["sessions"], list) or not isinstance(fixture["cases"], list):
        raise ValueError("Expected fixture session and case arrays")
    if not isinstance(fixture["settlement"], dict):
        raise ValueError("Expected settlement-currency accounts")
    sessions = _sessions(fixture["sessions"])
    results = [_case(case, fixture, sessions) for case in fixture["cases"]]
    if len({row["intent_id"] for row in results}) != len(results):
        raise ValueError("Each independent fixture case requires a distinct intent ID")
    return {
        "schema": "steamer-us-subbroker-result/v1", "origin": "synthetic", "mode": "offline_paper",
        "market": "US", "account": fixture["account"], "generation": fixture["generation"],
        "quantity_unit": "shares", "calendar_source": "fixture_dates_and_offsets",
        "settlement_basis": "fixture_fx_and_buying_power_excluding_fees",
        "case_basis": "independent_opening_balances", "cases": results, "broker_mutations": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    args = parser.parse_args()
    try:
        document = json.loads(args.fixture.read_text(encoding="utf-8-sig"))
        print(json.dumps(replay(document), ensure_ascii=True, sort_keys=True, allow_nan=False))
    except ProgramError as error:
        parser.exit(2, f"{error.code} {error.path}: {error.message}\n")
    except (OSError, ValueError, TypeError, RecursionError) as error:
        parser.exit(2, f"Invalid synthetic fixture: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
