"""Deterministic synthetic combination-card evaluator; no external effects."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from steamer_card_engine.standard_cards import number


KINDS = {"TW-C05", "TW-C08", "TW-C09", "TW-C10", "TW-C12", "TW-C13", "TW-C21"}


def evaluate(case: dict) -> dict:
    kind, cfg = case["card"], case["config"]
    if kind not in KINDS:
        raise ValueError("unsupported card")
    age = cfg.get("max_age", 5)
    if type(age) is not int or age < 0:
        raise ValueError("invalid max_age")
    threshold = number(cfg.get("price_threshold", "100"))
    volume_threshold = number(cfg.get("volume_threshold", "1000"))
    stop = number(cfg.get("stop", "90"))
    take = number(cfg.get("take", "110"))
    at = cfg.get("at", 100)
    if type(at) is not int or at < 0 or stop >= take:
        raise ValueError("invalid time or price thresholds")
    priorities = cfg.get("priority", ["take", "stop", "time"] if kind == "TW-C21"
                         else ["price", "volume"])
    expected = {"take", "stop", "time"} if kind == "TW-C21" else {"price", "volume"}
    if not isinstance(priorities, list) or len(priorities) != len(expected) or set(priorities) != expected:
        raise ValueError("priority must list each branch exactly once")
    target = cfg.get("mother_target", 1)
    if type(target) is not int or target <= 0:
        raise ValueError("invalid mother_target")
    trace, seen, observed = [], {}, {}
    filled = allocated = 0
    fired, last = False, -1
    for event in case["events"]:
        now = event["time"]
        if type(now) is not int or now < 0 or now < last:
            raise ValueError("events must have ordered nonnegative integer time")
        last = now
        typ = event["type"]
        if typ == "fill":
            if kind not in {"TW-C12", "TW-C13"}:
                raise ValueError("unexpected mother fill")
            fill_id, qty = event["id"], event["qty"]
            if not isinstance(fill_id, str) or not fill_id or type(qty) is not int or qty <= 0:
                raise ValueError("invalid fill")
            if fill_id in seen:
                if seen[fill_id] != qty:
                    raise ValueError("conflicting fill id")
                trace.append({"time": now, "state": "duplicate_fill"})
                continue
            if filled + qty > target:
                raise ValueError("mother fill exceeds target")
            seen[fill_id] = qty
            filled += qty
            trace.append({"time": now, "state": "mother_fill", "confirmed_qty": filled})
            continue
        if typ == "expire" and kind in {"TW-C12", "TW-C13"}:
            trace.append({"time": now, "state": "expired", "unallocated_qty": filled - allocated})
            break
        if typ != "observe":
            raise ValueError("unsupported event")
        if kind == "TW-C10" and (not isinstance(cfg.get("monitor_symbol"), str)
                                 or not cfg["monitor_symbol"]
                                 or event.get("symbol") != cfg["monitor_symbol"]):
            raise ValueError("observation does not match monitor symbol")
        for key, sample in event.get("values", {}).items():
            if key not in {"price", "volume"} or not isinstance(sample, dict):
                raise ValueError("invalid observation")
            timestamp = sample["observed_at"]
            if type(timestamp) is not int or timestamp < 0 or timestamp > now:
                raise ValueError("invalid observation time")
            if key in observed and timestamp < observed[key][1]:
                raise ValueError("observation time regressed")
            value = number(sample["value"])
            if (key == "price" and value <= 0) or (key == "volume" and value < 0):
                raise ValueError("invalid observed value")
            observed[key] = (value, timestamp, sample.get("quality") == "valid")
        valid = {key: value for key, (value, timestamp, quality) in observed.items()
                 if quality and now - timestamp <= age}
        price = valid.get("price")
        volume = valid.get("volume")
        if kind in {"TW-C12", "TW-C13"}:
            enabled = filled == target if kind == "TW-C12" else filled > allocated
            if enabled and price is not None and price >= threshold and filled > allocated:
                qty = filled - allocated
                allocated += qty
                trace.append({"time": now, "state": "simulated_intent", "qty": qty})
            continue
        if fired:
            continue
        if kind == "TW-C21":
            matched = {"take": price is not None and price >= take,
                       "stop": price is not None and price <= stop, "time": now >= at}
        else:
            matched = {"price": price is not None and price >= threshold,
                       "volume": volume is not None and volume >= volume_threshold}
        if kind == "TW-C08":
            if price is None or volume is None:
                trace.append({"time": now, "state": "waiting_for_data"})
            branches = ["price_and_volume"] if all(matched.values()) else []
        elif kind == "TW-C10":
            branches = ["price"] if matched["price"] else []
        else:
            branches = [branch for branch in priorities if matched[branch]]
        if not branches:
            continue
        branch = branches[0]
        if kind == "TW-C10":
            evidence = {"monitor_symbol": cfg["monitor_symbol"],
                        "target_symbol": cfg.get("target_symbol"),
                        "price": str(price), "observed_at": observed["price"][1]}
            capability = cfg.get("target_capability", {})
            if (not isinstance(cfg.get("target_symbol"), str) or not cfg["target_symbol"]
                    or not isinstance(cfg.get("target_session"), str) or not cfg["target_session"]
                    or not isinstance(capability, dict) or capability.get("type") != "tw_equity"
                    or capability.get("symbol") != cfg.get("target_symbol")
                    or capability.get("session") != cfg.get("target_session")
                    or capability.get("enabled") is not True):
                trace.append({"time": now, "state": "target_unavailable", "branch": branch,
                              **evidence})
                fired = True
                continue
            trace.append({"time": now, "state": "simulated_intent", "branch": branch,
                          **evidence})
            fired = True
            continue
        trace.append({"time": now, "state": "simulated_intent", "branch": branch})
        fired = True
    return {"card": kind, "trace": trace, "real_order_actions": 0,
            "integration": "standalone_synthetic_only"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        payload = json.loads(args.fixture.read_text(encoding="utf-8"))
        results = [{"id": item["id"], **evaluate(item)} for item in payload["scenarios"]]
        result, code = {"schema_version": "1", "status": "ok", "results": results}, 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result, code = {"schema_version": "1", "status": "invalid", "diagnostics": [str(exc)]}, 2
    print(json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
