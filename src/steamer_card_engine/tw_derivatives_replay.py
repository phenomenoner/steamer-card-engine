"""Synthetic domestic derivatives gate and replay, with no order submission.

Reference for TAIFEX index-futures session shape: https://www.taifex.com.tw/cht/2/tX
Product terms, calendars and margin in this fixture are synthetic declarations.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path


def decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"invalid {name}") from error
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{name} must be positive and finite")
    return result


def timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(hours=8):
        raise ValueError("timestamp must use UTC+08:00")
    return result


def replay(fixture: dict) -> dict:
    if fixture.get("schema") != "steamer-tw-derivatives/v1" or fixture.get("origin") != "synthetic":
        raise ValueError("synthetic steamer-tw-derivatives/v1 fixture required")
    calendar = fixture["calendar"]
    if not isinstance(calendar.get("source"), str) or not calendar["source"].strip():
        raise ValueError("explicit fixture calendar source required")
    days = [date.fromisoformat(value) for value in calendar["business_dates"]]
    if days != sorted(set(days)):
        raise ValueError("business dates must be unique and sorted")
    sessions = {}
    for row in calendar["night_sessions"]:
        opening = date.fromisoformat(row["open_date"])
        trading = date.fromisoformat(row["trading_date"])
        if opening in sessions or opening not in days or trading not in days:
            raise ValueError("invalid night-session calendar mapping")
        if not any(day > opening for day in days) or trading != min(day for day in days if day > opening):
            raise ValueError("night session must map to next explicit business date")
        sessions[opening] = trading
    contracts = {}
    for c in fixture["contracts"]:
        cid = c["id"]
        if not isinstance(cid, str) or not cid or cid in contracts:
            raise ValueError("unique explicit contract id required")
        if c.get("kind") not in {"future", "option"}:
            raise ValueError("contract kind must be future or option")
        expiry = date.fromisoformat(c["last_trade_date"])
        if expiry not in days:
            raise ValueError("last trade date must be in explicit calendar")
        if not isinstance(c.get("product"), str) or not c["product"] or not isinstance(c.get("currency"), str) or not c["currency"]:
            raise ValueError("product and currency required")
        if not isinstance(c.get("delivery_month"), str) or c["delivery_month"] != expiry.strftime("%Y-%m"):
            raise ValueError("explicit delivery month must match last trading date month")
        multiplier = decimal(c["multiplier"], "multiplier")
        tick = decimal(c["tick"], "tick")
        if c["kind"] == "option":
            decimal(c.get("strike"), "strike")
            if c.get("right") not in {"call", "put"}:
                raise ValueError("option requires call or put right")
        elif "strike" in c or "right" in c:
            raise ValueError("future cannot have option strike or right")
        expected_id = f"{c['product']}:{c['delivery_month']}:{c['kind']}"
        if c["kind"] == "option":
            expected_id += f":{c['right']}:{c['strike']}"
        if cid != expected_id:
            raise ValueError("contract id must identify explicit product, month, kind and option terms")
        if not isinstance(c.get("product_constraints"), dict):
            raise ValueError("product_constraints must be explicitly declared")
        contracts[cid] = (c, expiry, multiplier, tick)
    margin = []
    for item in fixture["margin"]:
        if item["contract"] not in contracts:
            raise ValueError("margin references unknown contract")
        margin.append((timestamp(item["known_at"]), item["contract"], decimal(item["amount"], "margin")))
    if len({(at, cid) for at, cid, _ in margin}) != len(margin):
        raise ValueError("ambiguous margin at same timestamp")
    authorizations = fixture["roll_authorizations"]
    if not isinstance(authorizations, list) or any(
        not isinstance(row, dict) or set(row) != {"from", "to"} or
        row["from"] not in contracts or row["to"] not in contracts or row["from"] == row["to"]
        for row in authorizations
    ):
        raise ValueError("invalid explicit roll authorizations")
    results = []
    for e in fixture["events"]:
        at = timestamp(e["at"])
        cid = e["contract"]
        result = {"id": e["id"], "eligible": False, "reason": None, "trading_date": None,
                  "margin": None}
        if cid not in contracts:
            result["reason"] = "unknown_or_alias_contract"
            results.append(result)
            continue
        c, expiry, multiplier, tick = contracts[cid]
        if time(15) <= at.time():
            open_date = at.date()
            trading_day = sessions.get(open_date)
            phase = "night"
        elif at.time() < time(5):
            open_date = at.date() - timedelta(days=1)
            trading_day = sessions.get(open_date)
            phase = "night"
        elif time(8, 45) <= at.time() < (time(13, 30) if at.date() == expiry else time(13, 45)):
            open_date = None
            trading_day = at.date() if at.date() in days else None
            phase = "day"
        else:
            open_date = None
            trading_day = None
            phase = "closed"
        result.update(phase=phase, trading_date=trading_day.isoformat() if trading_day else None,
                      contract=cid, contract_kind=c["kind"], product=c["product"],
                      delivery_month=c["delivery_month"], multiplier=str(multiplier), tick=str(tick),
                      currency=c["currency"], product_constraints=c["product_constraints"],
                      strike=c.get("strike"), right=c.get("right"))
        known = [(when, amount) for when, contract, amount in margin if contract == cid and when <= at]
        if known:
            latest = max(known, key=lambda row: row[0])
            result["margin"] = {"known_at": latest[0].isoformat(), "amount": str(latest[1]),
                                "currency": c["currency"], "origin": "synthetic"}
        if trading_day is None:
            result["reason"] = "calendar_or_session_unavailable"
        elif trading_day > expiry or (phase == "night" and open_date >= expiry):
            result["reason"] = "expired_contract"
        elif phase == "night" and c["product_constraints"].get("night_supported") is not True:
            result["reason"] = "night_capability_not_declared"
        elif not known:
            result["reason"] = "margin_unknown"
        elif e.get("kind") == "roll":
            target = e.get("to_contract")
            if {"from": cid, "to": target} not in authorizations:
                result["reason"] = "roll_not_authorized"
            elif trading_day > contracts[target][1]:
                result["reason"] = "roll_target_expired"
            elif contracts[target][0]["product"] != c["product"] or contracts[target][0]["kind"] != c["kind"] or contracts[target][1] <= expiry:
                result["reason"] = "invalid_roll_target"
            elif phase == "night" and contracts[target][0]["product_constraints"].get("night_supported") is not True:
                result["reason"] = "roll_target_night_capability_not_declared"
            elif not any(contract == target and when <= at for when, contract, _ in margin):
                result["reason"] = "roll_target_margin_unknown"
            else:
                target_margin = max(((when, amount) for when, contract, amount in margin
                                     if contract == target and when <= at), key=lambda row: row[0])
                result["roll_target"] = target
                result["roll_target_margin"] = {"known_at": target_margin[0].isoformat(),
                                                "amount": str(target_margin[1]),
                                                "currency": contracts[target][0]["currency"]}
                result["eligible"] = True
                result["reason"] = "authorized_roll_intent_only"
        elif e.get("kind") != "order":
            result["reason"] = "unsupported_event"
        elif isinstance(e.get("lots"), bool) or not isinstance(e.get("lots"), int) or e["lots"] <= 0:
            result["reason"] = "invalid_lots"
        else:
            try:
                price = decimal(e.get("price"), "price")
                if price % tick:
                    result["reason"] = "off_tick"
                elif e.get("side") not in {"buy", "sell"}:
                    result["reason"] = "invalid_side"
                else:
                    result.update(eligible=True, reason="synthetic_intent_only", lots=e["lots"],
                                  price=str(price))
            except (ValueError, InvalidOperation):
                result["reason"] = "invalid_price"
        results.append(result)
    return {"schema": "steamer-tw-derivatives-result/v1", "origin": "synthetic",
            "calendar_source": calendar["source"], "results": results, "broker_mutations": 0,
            "limitations": ["session clock is the modeled TAIFEX index-futures shape, not all domestic derivatives",
                            "calendar coverage is asserted complete by fixture; no live holiday lookup",
                            "all product, calendar and margin data are synthetic fixture declarations",
                            "eligibility covers modeled checks only; no margin sufficiency or execution",
                            "authorized roll is an intent, never an automatic order"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        doc = json.loads(args.fixture.read_text(encoding="utf-8-sig"))
        print(json.dumps(replay(doc), indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"tw derivatives: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
