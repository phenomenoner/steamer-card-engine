"""Synthetic TWSE odd-lot session gate; no matcher or broker effects.

Rule references: https://www.twse.com.tw/zh/products/system/trading.html
https://twse-regulation.twse.com.tw/TW/int/DAT01.aspx?FLCODE=FE399225
Calendar and securities eligibility are fixture assertions, not live market facts.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from .taiwan_market import (
    BOARD_LOT, INTRADAY_ODD_LOT, VENUES, SessionPhase, session_phase, stock_tick,
)

AFTER_HOURS_ODD_LOT = "TW_AFTER_HOURS_ODD_LOT"
SESSIONS = (BOARD_LOT, INTRADAY_ODD_LOT, AFTER_HOURS_ODD_LOT)


def _price(value: object, venue: str, day: date) -> tuple[Decimal, Decimal]:
    if not isinstance(value, str):
        raise ValueError("price must be a decimal string")
    try:
        price = Decimal(value)
        if not price.is_finite() or price <= 0:
            raise ValueError("price must be positive and finite")
        tick = stock_tick(price, venue, day)
        return price, tick
    except InvalidOperation as exc:
        raise ValueError("invalid price") from exc


def _quantity(event: dict, session: str) -> tuple[int, str | None]:
    if ("shares" in event) == ("lots" in event):
        return 0, "specify_exactly_one_quantity_unit"
    unit = "shares" if "shares" in event else "lots"
    value = event[unit]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return 0, "invalid_quantity"
    if session == BOARD_LOT:
        shares = value * 1000 if unit == "lots" else value
        return shares, None if shares % 1000 == 0 else "board_lot_requires_1000_shares"
    if unit != "shares" or value > 999:
        return 0, "odd_lot_requires_1_to_999_shares"
    return value, None


def replay(fixture: dict) -> dict:
    if fixture.get("schema") != "steamer-odd-lot/v1" or fixture.get("origin") != "synthetic":
        raise ValueError("synthetic steamer-odd-lot/v1 fixture required")
    dates = frozenset(date.fromisoformat(day) for day in fixture["trade_dates"])
    stream = fixture["stream"]
    if (stream.get("venue") not in VENUES or stream.get("session") not in SESSIONS
            or not isinstance(stream.get("symbol"), str) or not stream["symbol"]):
        raise ValueError("invalid stream")
    if stream["venue"] != "TWSE":
        raise ValueError("only TWSE session rules are modeled")
    results = []
    for event in fixture["events"]:
        stamp = datetime.fromisoformat(event["at"])
        if stamp.utcoffset() != timedelta(hours=8):
            raise ValueError("timestamp must use Taiwan UTC+08:00")
        day, clock = stamp.date(), stamp.time()
        kind = event["kind"]
        if kind not in {"update", "trial", "pending", "normal", "order"}:
            raise ValueError("unknown event kind")
        matching = all(event.get(key) == stream[key] for key in ("symbol", "venue", "session"))
        row = {"id": event["id"], "kind": kind, "observation": False,
               "order_eligible": False, "reason": None}
        if not matching:
            row["reason"] = "different_stream"
            results.append(row)
            continue
        session = stream["session"]
        if session == INTRADAY_ODD_LOT and day < date(2020, 10, 26):
            row["reason"] = "unsupported_date"
            results.append(row)
            continue
        if session == AFTER_HOURS_ODD_LOT:
            accepting = day in dates and time(13, 40) <= clock < time(14, 30)
            phase = "after_hours_accepting" if accepting else "closed_or_auction_unmodeled"
            observable = False
        else:
            phase = session_phase(stamp, session, dates)
            accepting = phase in {SessionPhase.OPENING_TRIAL, SessionPhase.CONTINUOUS,
                                  SessionPhase.ODD_LOT_AUCTION, SessionPhase.CLOSING_TRIAL}
            observable = phase in {SessionPhase.CONTINUOUS, SessionPhase.ODD_LOT_AUCTION}
        row["phase"] = str(phase)
        if kind in {"trial", "pending", "update"}:
            row["reason"] = "non_trade_observation"
        elif kind == "normal" and not observable:
            row["reason"] = "normal_trade_not_observable_in_phase"
        elif kind == "order" and not accepting:
            row["reason"] = "orders_not_accepted_in_phase"
        else:
            try:
                price, tick = _price(event.get("price"), stream["venue"], day)
                shares, error = _quantity(event, session)
                row.update(price=str(price), tick=str(tick), shares=shares)
                if error:
                    row["reason"] = error
                elif price % tick:
                    row["reason"] = "off_tick"
                elif kind == "order" and event.get("side") not in {"buy", "sell"}:
                    row["reason"] = "invalid_side"
                else:
                    row["observation"] = kind == "normal"
                    row["order_eligible"] = kind == "order"
            except ValueError:
                row["reason"] = "invalid_price"
        results.append(row)
    return {"schema": "steamer-odd-lot-result/v1", "origin": "synthetic",
            "stream": stream.copy(), "results": results, "broker_mutations": 0,
            "limitations": ["order eligibility covers only modeled stream, time, quantity, price tick and side",
                            "fixture calendar and symbol eligibility are assumed",
                            "after-hours auction and execution are not modeled"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path, help="Synthetic JSON fixture")
    args = parser.parse_args()
    try:
        value = json.loads(args.fixture.read_text(encoding="utf-8-sig"))
        print(json.dumps(replay(value), indent=2))
    except (ValueError, TypeError, KeyError, OSError) as error:
        parser.exit(2, f"odd-lot replay: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
