from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

from steamer_card_engine.odd_lot_replay import replay

FIXTURE = Path(__file__).resolve().parents[1] / "examples/offline/tw-odd-lot.json"


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8-sig"))


def event(at, kind="order", session="TW_INTRADAY_ODD_LOT", **extra):
    return {"id": at, "at": at, "kind": kind, "venue": "TWSE", "session": session,
            "symbol": "DEMO_A", "side": "buy", "price": "103", "shares": 1, **extra}


def test_fixture_isolated_and_kind_gates():
    result = replay(fixture())
    rows = {row["id"]: row for row in result["results"]}
    assert result["broker_mutations"] == 0
    assert rows["wrong-board"]["reason"] == rows["wrong-after"]["reason"] == "different_stream"
    assert rows["trial"]["reason"] == "non_trade_observation"
    assert rows["valid-order"]["order_eligible"]
    assert rows["normal"]["observation"]
    assert rows["bad-price"]["reason"] == "off_tick"


def test_date_transition_phase_and_units():
    f = fixture()
    f["trade_dates"] = ["2026-12-04", "2026-12-08"]
    f["events"] = [event("2026-12-04T08:30:00+08:00"),
                   event("2026-12-04T09:00:00+08:00"),
                   event("2026-12-04T09:09:00+08:00", "normal"),
                   event("2026-12-04T09:10:00+08:00", "normal"),
                   event("2026-12-08T08:30:00+08:00"),
                   event("2026-12-08T09:00:00+08:00", "normal"),
                   event("2026-12-08T09:01:00+08:00", shares=1000),
                   event("2026-12-08T09:01:01+08:00", kind="update")]
    rows = replay(f)["results"]
    assert rows[0]["reason"] == "orders_not_accepted_in_phase"
    assert rows[1]["order_eligible"] and not rows[2]["observation"]
    assert rows[3]["observation"] and rows[4]["order_eligible"] and rows[5]["observation"]
    assert rows[6]["reason"] == "odd_lot_requires_1_to_999_shares"
    assert rows[7]["reason"] == "non_trade_observation"


def test_after_hours_order_and_pending_are_not_normal_trades():
    f = fixture()
    f["stream"]["session"] = "TW_AFTER_HOURS_ODD_LOT"
    s = f["stream"]["session"]
    f["events"] = [event("2026-12-08T13:39:59+08:00", session=s),
                   event("2026-12-08T13:40:00+08:00", session=s),
                   event("2026-12-08T14:29:59+08:00", session=s),
                   event("2026-12-08T14:30:00+08:00", session=s),
                   event("2026-12-08T14:20:00+08:00", "pending", session=s),
                   event("2026-12-08T14:20:00+08:00", "normal", session=s)]
    rows = replay(f)["results"]
    assert not rows[0]["order_eligible"] and rows[1]["order_eligible"]
    assert rows[2]["order_eligible"] and not rows[3]["order_eligible"]
    assert rows[4]["reason"] == "non_trade_observation" and not rows[5]["observation"]
    f2 = deepcopy(f)
    f2["trade_dates"] = []
    assert not any(row["order_eligible"] for row in replay(f2)["results"])


def test_standalone_cli():
    run = subprocess.run([sys.executable, "-m", "steamer_card_engine.odd_lot_replay", str(FIXTURE)],
                         check=True, capture_output=True, text=True)
    assert json.loads(run.stdout)["broker_mutations"] == 0
