"""Small, synthetic-only timed-card simulator; quantities are board lots.

No broker, real clock, persistence or executable trading interface is used.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path

from steamer_card_engine.taiwan_market import BOARD_LOT, SessionPhase, session_phase


class TimedCards:
    def __init__(self, config: dict, state: dict | None = None):
        self.config = deepcopy(config)
        if config["case"] not in {f"TW-C{i}" for i in range(14, 21)}:
            raise ValueError("unsupported case")
        self.days = frozenset(date.fromisoformat(day) for day in config["trade_dates"])
        if not self.days or config["target"] <= 0 or config["daily_cap"] <= 0:
            raise ValueError("positive target, daily cap and explicit calendar required")
        self.state = deepcopy(state) if state is not None else {
            "last_at": None, "seen": {}, "orders": {}, "filled": 0,
            "daily": {}, "used_slots": [], "triggered": False, "actions": [],
        }

    def snapshot(self) -> dict:
        return deepcopy(self.state)

    def apply(self, event: dict) -> None:
        state = self.state
        eid = event["id"]
        canonical = json.dumps(event, sort_keys=True, separators=(",", ":"))
        if eid in state["seen"]:
            if state["seen"][eid] != canonical:
                raise ValueError("conflicting event id")
            return
        at = datetime.fromisoformat(event["at"])
        if at.utcoffset() != timedelta(hours=8):
            raise ValueError("Taiwan offset required")
        if state["last_at"] is not None and at < datetime.fromisoformat(state["last_at"]):
            raise ValueError("event time regression")
        kind = event["kind"]
        if kind == "report":
            order = state["orders"][event["order_id"]]
            status = event["status"]
            if order["status"] in ("filled", "canceled", "rejected"):
                raise ValueError("terminal order")
            delta = event.get("fill", 0)
            if not isinstance(delta, int) or isinstance(delta, bool) or delta < 0 or delta > order["remaining"]:
                raise ValueError("invalid fill")
            if status not in ("working", "unknown", "canceled", "rejected", "filled"):
                raise ValueError("invalid status")
            remaining = order["remaining"] - delta
            if (status == "filled") != (remaining == 0):
                raise ValueError("filled status must match remaining")
            order["remaining"] = remaining
            order["status"] = status
            state["filled"] += delta
        elif kind == "tick":
            self._tick(at, event)
        else:
            raise ValueError("invalid event kind")
        state["seen"][eid] = canonical
        state["last_at"] = event["at"]

    def _tick(self, at: datetime, event: dict) -> None:
        s, c = self.state, self.config
        day = at.date().isoformat()
        phase = session_phase(at, BOARD_LOT, self.days)
        if at.date() not in self.days or phase.value not in c.get(
            "allowed_phases", [SessionPhase.CONTINUOUS.value]
        ):
            return
        if any(order["status"] == "unknown" for order in s["orders"].values()):
            return
        reserved = sum(o["remaining"] for o in s["orders"].values()
                       if o["status"] in ("working", "unknown"))
        room = min(c["target"] - s["filled"] - reserved,
                   c["daily_cap"] - s["daily"].get(day, 0))
        if room <= 0:
            return
        case = c["case"]
        slot = day
        desired = c.get("batch", c["target"])
        clock = at.time().replace(tzinfo=None)
        start = time.fromisoformat(c.get("start", "09:00:00"))
        end = time.fromisoformat(c.get("end", "13:25:00"))
        if not start <= clock < end:
            return
        if case in ("TW-C14", "TW-C15", "TW-C16"):
            if not event.get("trigger", False):
                return
            if case in ("TW-C14", "TW-C15") and reserved:
                return
            if case == "TW-C14" and s["triggered"]:
                return
            if case == "TW-C15" and s["filled"]:
                return
            # One attempt per distinct trigger, with existing commitments deducted.
            slot = event["id"]
        elif case in ("TW-C18", "TW-C19"):
            times = c["slots"]
            # A missed exact slot is skipped, never made up at a later tick.
            current = clock.isoformat()
            if current not in times:
                return
            index = times.index(current)
            slot = day + "/" + current
            if case == "TW-C18":
                base, extra = divmod(c["target"], len(times))
                desired = base + (index < extra)
        if slot in s["used_slots"] or desired <= 0:
            return
        amount = min(desired, room)
        order_id = "paper-" + case + "-" + slot
        s["orders"][order_id] = {"remaining": amount, "status": "working"}
        s["daily"][day] = s["daily"].get(day, 0) + amount
        s["used_slots"].append(slot)
        s["triggered"] = True
        s["actions"].append({"event_id": event["id"], "order_id": order_id, "lots": amount})


def run_fixture(fixture: dict) -> list[dict]:
    output = []
    for case in fixture["cases"]:
        engine = TimedCards(case["config"])
        for event in case["events"]:
            engine.apply(event)
        output.append({"case": case["config"]["case"], "state": engine.snapshot()})
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay synthetic offline timed-card fixtures")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    print(json.dumps(run_fixture(json.loads(args.fixture.read_text(encoding="utf-8"))),
                     sort_keys=True, ensure_ascii=False))


if __name__ == "__main__":
    main()
