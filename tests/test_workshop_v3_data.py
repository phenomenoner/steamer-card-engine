from copy import deepcopy

import pytest

from steamer_card_engine.card_program import digest
from steamer_card_engine.workshop_v3_data import calendar_dataset, phase_at, synthetic_input, visible_events


def test_manifest_is_reproducible_and_binds_calendar_and_event_content():
    data = synthetic_input()
    assert data == synthetic_input()
    manifest = data["manifest"]
    assert manifest["calendar_digest"] == digest(manifest["calendar"])
    assert manifest["events_digest"] == digest(data["events"])
    assert manifest["digest"] == digest({k: v for k, v in manifest.items() if k != "digest"})
    changed = deepcopy(data["events"])
    changed[1]["payload"]["price"] = "102"
    assert digest(changed) != manifest["events_digest"]


def test_calendar_is_explicit_and_closed_session_is_not_a_market_calendar_claim():
    data = synthetic_input()
    assert phase_at(data, "2026-12-09T09:00:00+08:00") == "continuous"
    assert phase_at(data, "2026-12-10T09:00:00+08:00") == "closed"
    with pytest.raises(ValueError):
        phase_at(data, "2026-12-11T09:00:00+08:00")
    with pytest.raises(ValueError):
        phase_at(data, "2026-12-09T09:00:00")


def test_late_data_and_revision_are_not_visible_before_availability():
    data = synthetic_input()
    def revisions(at):
        return [(event["id"], event["revision"]) for event in visible_events(data, at)]
    assert revisions("2026-12-09T09:00:04+08:00") == [("quote-1", "1")]
    assert revisions("2026-12-09T09:00:05+08:00") == [("quote-1", "1"), ("quote-2", "1")]
    assert revisions("2026-12-09T09:00:08+08:00")[-1] == ("quote-2", "2")
    assert data["events"][1]["event_at"] == data["events"][2]["event_at"]
    output = visible_events(data, "2026-12-09T09:00:08+08:00")
    output[0]["payload"]["price"] = "0"
    assert data["events"][0]["payload"]["price"] == "100.0"


def test_runtime_calendar_dataset_preserves_delivery_order_and_closed_date():
    live_day = calendar_dataset("calendar-open")
    quotes = [row for row in live_day.frames if row["kind"] in ("trade", "revision")]
    assert [row["at"] for row in quotes] == ["09:00:00", "09:00:05", "09:00:08"]
    assert quotes[1]["event_at"] == quotes[2]["event_at"]
    assert [row["revision"] for row in quotes] == ["1", "1", "2"]
    assert quotes[-1]["quotes"]["DEMO-A"]["lots"] == 0
    closed_day = calendar_dataset("calendar-closed")
    assert closed_day.frames[0]["kind"] == "close" and not closed_day.universe
    assert live_day.source_hash != closed_day.source_hash
