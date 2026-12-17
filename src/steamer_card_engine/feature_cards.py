"""Synthetic feature-card evaluator: observations, signals and paper previews only."""
from __future__ import annotations

import argparse
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from .card_program import ProgramError
from .deck_composition import _time, decode_composition
from .odd_lot_replay import replay as odd_lot_replay
from .taiwan_market import INTRADAY_ODD_LOT


def number(value):
    try:
        if not isinstance(value, str):
            raise ValueError("expected decimal string")
        result = Decimal(value)
        if not result.is_finite():
            raise ValueError("expected finite decimal")
        return result
    except InvalidOperation as exc:
        raise ValueError("invalid decimal") from exc


def integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"expected integer {minimum}..{maximum}")
    return value


def condition_card(case):
    """Evaluate a bounded AND/OR tree with three-valued unknown propagation."""
    now = _time(case["at"], "condition.at")
    max_nodes = integer(case["max_nodes"], 1, 128)
    max_depth = integer(case["max_depth"], 1, 12)
    max_age = integer(case["max_age_seconds"], 0, 86400)
    nodes = [0]
    leaves = []

    def evaluate(node, path, depth):
        nodes[0] += 1
        if nodes[0] > max_nodes or depth > max_depth:
            raise ValueError("CONDITION_BUDGET_EXCEEDED")
        if not isinstance(node, dict):
            raise ValueError(f"{path}: expected object")
        op = node.get("op")
        if op in ("and", "or"):
            children = node.get("children")
            if not isinstance(children, list) or not children:
                raise ValueError(f"{path}: nonempty children required")
            values = [evaluate(child, f"{path}.children[{i}]", depth + 1)
                      for i, child in enumerate(children)]
            if op == "and":
                return False if False in values else (None if None in values else True)
            return True if True in values else (None if None in values else False)
        if op != "gte":
            raise ValueError(f"{path}: unknown operator")
        observed = case["observations"].get(node["observation"])
        reason, value = None, None
        if observed is None:
            reason = "missing_data"
        elif observed.get("stream") != node["stream"]:
            reason = "different_stream"
        else:
            at = _time(observed.get("observed_at"), f"{path}.observed_at")
            available = _time(observed.get("available_at"), f"{path}.available_at")
            if at > available or available > now:
                reason = "unavailable_data"
            elif now - at > timedelta(seconds=max_age):
                reason = "stale_data"
            else:
                value = number(observed["value"]) >= number(node["threshold"])
        leaves.append({"path": path, "observation": node["observation"], "value": value, "reason": reason})
        return value

    truth = evaluate(case["expression"], "expression", 1)
    funded = case["paper_resource_available"]
    if type(funded) is not bool:
        raise ValueError("paper_resource_available must be boolean")
    return {"card": "TW-C11", "observations": leaves,
            "signal": "triggered" if truth is True else "not_triggered" if truth is False else "unknown",
            "paper_intent": "preview" if truth is True and funded else "blocked_resource" if truth is True else "none",
            "nodes": nodes[0]}


def odd_lot_card(case):
    fixture = case["fixture"]
    if fixture["stream"]["session"] != INTRADAY_ODD_LOT:
        raise ValueError("intraday odd-lot stream required")
    result = odd_lot_replay(fixture)
    threshold = number(case["threshold"])
    rows = result["results"]
    events = fixture["events"]
    observations = []
    signaled = False
    previews = []
    previous = None
    for event, row in zip(events, rows, strict=True):
        event_time = _time(event["at"], "odd_lot.event.at")
        if previous is not None and event_time < previous:
            raise ValueError("odd-lot events must be chronological")
        previous = event_time
        if row["kind"] == "normal":
            trigger = row["observation"] and number(row["price"]) >= threshold
            signaled = signaled or trigger
            observations.append({"id": row["id"], "valid": row["observation"], "reason": row["reason"], "signal": bool(trigger)})
        elif row["kind"] == "order":
            previews.append({"id": row["id"], "paper_intent": "preview" if signaled and row["order_eligible"] else "none",
                             "shares": row.get("shares"), "eligibility_reason": row["reason"]})
    return {"card": "TW-C22", "observations": observations, "signal": "triggered" if signaled else "not_triggered", "paper_intents": previews,
            "limitations": result["limitations"]}


def moving_average_card(case):
    """Cross compares last two closes to their respective trailing simple averages."""
    now = _time(case["at"], "ma.at")
    period = integer(case["period"], 2, 1000)
    max_age = integer(case["max_age_seconds"], 0, 86400)
    interval = integer(case["interval_seconds"], 1, 86400)
    if case["direction"] not in ("up", "down"):
        raise ValueError("direction must be up or down")
    accepted, observations, last_end = [], [], None
    for i, bar in enumerate(case["bars"]):
        end = _time(bar["end_at"], f"bars[{i}].end_at")
        available = _time(bar["available_at"], f"bars[{i}].available_at")
        if last_end is not None and end <= last_end:
            raise ValueError("bar end times must be strictly increasing")
        last_end = end
        if type(bar["closed"]) is not bool:
            raise ValueError("bar closed must be boolean")
        reason = None
        if not bar["closed"] or end > now:
            reason = "unfinished_bar"
        elif available < end:
            raise ValueError("bar available before close")
        elif available > now:
            reason = "unavailable_bar"
        else:
            accepted.append((end, number(bar["close"])))
        observations.append({"index": i, "reason": reason})
    base = {"card": "TW-C24", "observations": observations, "signal": "not_triggered", "paper_intent": "none"}
    if any(row["reason"] == "unavailable_bar" for row in observations):
        return {**base, "reason": "unavailable_bars"}
    if len(accepted) < period + 1:
        return {**base, "reason": "insufficient_warmup"}
    window = accepted[-period-1:]
    if any(b[0] - a[0] != timedelta(seconds=interval) for a, b in zip(window, window[1:])):
        return {**base, "reason": "bar_gap"}
    if now - accepted[-1][0] > timedelta(seconds=max_age):
        return {**base, "reason": "stale_bars"}
    previous = accepted[-period-1:-1]
    current = accepted[-period:]
    previous_avg = sum((x[1] for x in previous), Decimal(0)) / period
    current_avg = sum((x[1] for x in current), Decimal(0)) / period
    old, new = previous[-1][1], current[-1][1]
    cross = old <= previous_avg and new > current_avg if case["direction"] == "up" else old >= previous_avg and new < current_avg
    return {**base, "signal": "triggered" if cross else "not_triggered", "paper_intent": "preview" if cross else "none", "reason": None,
            "previous_average": str(previous_avg), "current_average": str(current_avg)}


def run_fixture(doc):
    if doc.get("schema") != "steamer-feature-cards/v1" or doc.get("origin") != "synthetic":
        raise ValueError("synthetic steamer-feature-cards/v1 fixture required")
    return {"schema": "steamer-feature-cards-result/v1", "origin": "synthetic",
            "condition": condition_card(doc["condition"]), "odd_lot": odd_lot_card(doc["odd_lot"]),
            "moving_average": moving_average_card(doc["moving_average"]), "broker_mutations": 0}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv=None):
    parser = Parser(description=__doc__)
    parser.add_argument("file", type=Path)
    try:
        args = parser.parse_args(argv)
        result = run_fixture(decode_composition(args.file.read_bytes()))
        code = 0
    except (ValueError, TypeError, KeyError, OSError, ProgramError) as exc:
        result, code = {"status": "invalid", "error": str(exc)}, 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
