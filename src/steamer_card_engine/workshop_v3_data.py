"""Bounded, deterministic synthetic input for offline workshop development."""

from datetime import date, datetime

from .card_program import digest
from .taiwan_market import BOARD_LOT, SessionPhase, session_phase
from .workshop_replay import Dataset


def _stamp(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("timestamp must include an offset")
    return result


def synthetic_input() -> dict:
    """Return a fresh manifest and ordered event envelopes; no external inputs are read."""
    calendar = {
        "id": "synthetic-tw-calendar", "revision": "1", "timezone": "+08:00",
        "trade_dates": ["2026-12-09"], "closed_dates": ["2026-12-10"],
        "session": BOARD_LOT,
    }
    source = {"id": "workshop-v3-synthetic", "revision": "1", "kind": "synthetic"}
    events = [
        {"id": "quote-1", "revision": "1", "event_at": "2026-12-09T09:00:00+08:00",
         "available_at": "2026-12-09T09:00:00+08:00", "session": BOARD_LOT,
         "payload": {"symbol": "DEMO-A", "price": "100.0"}},
        {"id": "quote-2", "revision": "1", "event_at": "2026-12-09T09:00:01+08:00",
         "available_at": "2026-12-09T09:00:05+08:00", "session": BOARD_LOT,
         "payload": {"symbol": "DEMO-A", "price": "101.0"}},
        {"id": "quote-2", "revision": "2", "event_at": "2026-12-09T09:00:01+08:00",
         "available_at": "2026-12-09T09:00:08+08:00", "session": BOARD_LOT,
         "payload": {"symbol": "DEMO-A", "price": "101.5"}},
    ]
    manifest = {
        "schema": "workshop-v3-offline-input/1", "source": source,
        "calendar": calendar, "calendar_digest": digest(calendar),
        "events_digest": digest(events),
        "use": "offline development and testing", "redistribution": "repository license",
    }
    manifest["digest"] = digest(manifest)
    return {"manifest": manifest, "events": events}


def phase_at(data: dict, at: str) -> str:
    """Classify only explicitly enumerated dates, in the fixture's local timezone."""
    calendar = data["manifest"]["calendar"]
    stamp = _stamp(at)
    if stamp.strftime("%z") != "+0800":
        raise ValueError("fixture calendar requires +08:00")
    day = stamp.date().isoformat()
    if day not in calendar["trade_dates"] and day not in calendar["closed_dates"]:
        raise ValueError("date is outside fixture calendar")
    dates = frozenset(date.fromisoformat(item) for item in calendar["trade_dates"])
    return session_phase(stamp, calendar["session"], dates).value


def visible_events(data: dict, at: str) -> list[dict]:
    """Return all revisions available by the clock, in original delivery order."""
    clock = _stamp(at)
    return [event.copy() | {"payload": event["payload"].copy()}
            for event in data["events"] if _stamp(event["available_at"]) <= clock]


def calendar_dataset(source: str) -> Dataset:
    fixture = synthetic_input()
    manifest = fixture["manifest"]
    calendar = manifest["calendar"]
    is_closed = source == "calendar-closed"
    day = calendar["closed_dates" if is_closed else "trade_dates"][0]
    rows = []
    universe = ()
    if not is_closed:
        universe = ({"symbol": "DEMO-A", "reference": 100, "volume": 3100, "eligible": True},)
        rows.append({"at": "08:45", "kind": "pool", "label": "盤前資料"})
        seen = set()
        for event in visible_events(fixture, day + "T13:30:00+08:00"):
            if event["event_at"][:10] != day or phase_at(fixture, event["available_at"]) != SessionPhase.CONTINUOUS.value:
                continue
            payload = event["payload"]
            correction = event["id"] in seen
            seen.add(event["id"])
            rows.append({"at": _stamp(event["available_at"]).time().isoformat(),
                         "kind": "revision" if correction else "trade", "label": f'{event["id"]} v{event["revision"]}',
                         "event_at": event["event_at"], "available_at": event["available_at"],
                         "revision": event["revision"],
                         "quotes": {payload["symbol"]: {"price": payload["price"], "lots": 0 if correction else 1}}})
    rows.append({"at": "13:30", "kind": "close", "label": "休市，無行情" if is_closed else "模擬收盤"})
    title = "休市日合成案例" if is_closed else "晚到與修訂合成案例"
    return Dataset(source, title, "synthetic", digest([manifest["digest"], day, rows]), day, universe, tuple(rows),
                   {"行情事件": sum(row["kind"] == "trade" for row in rows)},
                   f'日曆 {calendar["id"]} v{calendar["revision"]} · +08:00')
