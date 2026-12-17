"""Offline synthetic standard-card signals; no order or broker integration."""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path


KINDS = {"TW-C01", "TW-C02", "TW-C03", "TW-C06", "TW-C07", "TW-C23"}


def number(value: object) -> Decimal:
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError("expected finite decimal")
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError("expected finite decimal")
        return result
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("expected finite decimal") from exc


def evaluate(scenario: dict) -> dict:
    """Evaluate ordered, synthetic events. Time is an explicit integer in seconds."""
    kind = scenario["card"]
    if kind not in KINDS:
        raise ValueError("unsupported card")
    config, events = scenario["config"], scenario["events"]
    threshold = number(config["threshold"])
    direction = config.get("direction", "gte")
    if direction not in ("gte", "lte"):
        raise ValueError("direction must be gte or lte")
    if kind in {"TW-C06", "TW-C07"} and (threshold <= 0 or
            (kind == "TW-C07" and threshold > 100)):
        raise ValueError("invalid trailing distance")
    activation = number(config["activation"]) if kind in {"TW-C06", "TW-C07"} else None
    start, end = config.get("start", 0), config.get("end", 86400)
    max_age = config.get("max_age", 5)
    cooldown = config.get("cooldown", 0)
    if any(type(x) is not int or x < 0 for x in (start, end, max_age, cooldown)) or start > end:
        raise ValueError("invalid time configuration")
    trace, high, day, previous_time, previous_volume = [], None, None, None, None
    blocked, fired, last_notification = False, False, None
    for event in events:
        now, observed, event_day = event["time"], event["observed_at"], event["day"]
        if (type(now) is not int or type(observed) is not int or now < 0 or observed < 0
                or observed > now or not isinstance(event_day, str) or not event_day):
            raise ValueError("invalid event time or day")
        if previous_time is not None and now < previous_time:
            raise ValueError("events must be ordered by time")
        previous_time = now
        if event_day != day:
            day, high, previous_volume = event_day, None, None
        if event.get("gap"):
            blocked = True
        if blocked and event.get("reconciled"):
            if kind in {"TW-C06", "TW-C07"} and high is not None:
                confirmed = number(event.get("confirmed_high"))
                if confirmed < high:
                    raise ValueError("confirmed high cannot decrease")
                high = confirmed
            blocked = False
        if blocked:
            trace.append({"time": now, "state": "needs_reconciliation"})
            continue
        if not start <= now % 86400 <= end or event.get("quality") != "valid" or now - observed > max_age:
            trace.append({"time": now, "state": "data_unavailable"})
            continue
        if fired and kind != "TW-C23":
            continue
        if kind == "TW-C02":
            value = number(event["cumulative_volume"])
            if value < 0 or (previous_volume is not None and value < previous_volume):
                trace.append({"time": now, "state": "invalid_cumulative_volume"})
                continue
            previous_volume = value
        else:
            value = number(event["price"])
            if value <= 0:
                raise ValueError("price must be positive")
        if kind == "TW-C03":
            if event.get("reference_status") != "valid" or "reference_price" not in event:
                trace.append({"time": now, "state": "reference_unavailable"})
                continue
            reference = number(event["reference_price"])
            if reference <= 0:
                trace.append({"time": now, "state": "reference_unavailable"})
                continue
            value = (value - reference) / reference * 100
        if kind in {"TW-C06", "TW-C07"}:
            if high is None and value >= activation:
                high = value
            elif high is not None:
                high = max(high, value)
            if high is None:
                continue
            limit = high - threshold if kind == "TW-C06" else high * (1 - threshold / 100)
            matched = value <= limit
        else:
            matched = value >= threshold if direction == "gte" else value <= threshold
        if matched:
            if kind == "TW-C23":
                if last_notification is None or now - last_notification >= cooldown:
                    trace.append({"time": now, "state": "notification"})
                    last_notification = now
            else:
                trace.append({"time": now, "state": "signal"})
                fired = True
    return {"card": kind, "trace": trace, "order_actions": 0,
            "integration": "standalone_offline_signal_only"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        payload = json.loads(args.fixture.read_text(encoding="utf-8"))
        results = [{"id": item["id"], **evaluate(item)} for item in payload["scenarios"]]
        output = {"schema_version": "1", "status": "ok", "results": results}
        code = 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        output = {"schema_version": "1", "status": "invalid", "diagnostics": [str(exc)]}
        code = 2
    print(json.dumps(output, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
