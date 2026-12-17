import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.taiwan_market import (
    BOARD_LOT,
    INTRADAY_ODD_LOT,
    SessionPhase,
    session_phase,
    shares_per_unit,
    stock_tick,
)


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


@pytest.mark.parametrize(("stamp", "board", "phase"), [
    ("2026-12-04T08:55:00", INTRADAY_ODD_LOT, SessionPhase.CLOSED),
    ("2026-12-04T09:05:00", INTRADAY_ODD_LOT, SessionPhase.OPENING_TRIAL),
    ("2026-12-04T09:10:00", INTRADAY_ODD_LOT, SessionPhase.ODD_LOT_AUCTION),
    ("2026-12-05T09:10:00", BOARD_LOT, SessionPhase.CLOSED),
    ("2026-12-07T08:35:00", INTRADAY_ODD_LOT, SessionPhase.OPENING_TRIAL),
    ("2026-12-07T09:00:00", INTRADAY_ODD_LOT, SessionPhase.ODD_LOT_AUCTION),
    ("2026-12-07T09:00:00", BOARD_LOT, SessionPhase.CONTINUOUS),
    ("2026-12-07T13:25:00", BOARD_LOT, SessionPhase.CLOSING_TRIAL),
    ("2026-12-07T13:25:00", INTRADAY_ODD_LOT, SessionPhase.ODD_LOT_AUCTION),
    ("2026-12-07T13:30:00", BOARD_LOT, SessionPhase.CLOSING_AUCTION),
    ("2026-12-07T13:30:01", BOARD_LOT, SessionPhase.CLOSED),
])
def test_session_phases(stamp, board, phase):
    calendar = frozenset({date(2026, 12, 4), date(2026, 12, 7)})
    assert session_phase(datetime.fromisoformat(stamp), board, calendar) == phase


@pytest.mark.parametrize(("amount", "step"), [
    ("9.99", ".01"), ("10", ".05"), ("50", ".10"),
    ("100", ".50"), ("500", "1"), ("1000", "5"),
])
def test_current_stock_price_tiers(amount, step):
    assert stock_tick(Decimal(amount), "TWSE", date(2026, 12, 8)) == Decimal(step)
    assert stock_tick(Decimal(amount), "OTC", date(2026, 12, 8)) == Decimal(step)


def test_high_price_tier_effective_date_and_quantity_unit():
    value = Decimal("1001")
    assert stock_tick(value, "TWSE", date(2027, 7, 2)) == Decimal("5")
    assert stock_tick(value, "TWSE", date(2027, 7, 5)) == Decimal("1")
    assert shares_per_unit(BOARD_LOT, 1000) == 1000
    assert shares_per_unit(INTRADAY_ODD_LOT, 1000) == 1


def cli(*args):
    return subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine", *args],
                          capture_output=True, check=False, text=True)


def test_replay_ignores_other_streams_and_uses_board_lot_quantity(tmp_path):
    plan = tmp_path / "plan.json"
    target = tmp_path / "target.json"
    scenario = tmp_path / "scenario.json"
    result = cli("author", "compile", "--deck", str(EXAMPLES / "tw-oco-deck.toml"),
                 "--out", str(plan), "--json")
    assert result.returncode == 0, result.stdout

    profile = json.loads((EXAMPLES / "tw-fixture-v1.json").read_bytes())
    profile["contracts"]["DEMO_A"] = {"venue": "TWSE", "tick_rule": "common_stock"}
    target.write_text(json.dumps(profile), encoding="utf-8")
    source = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    source.pop("expected")
    base = {"kind": "quote", "symbol": "DEMO_A", "price": "108",
            "session": BOARD_LOT, "venue": "TWSE",
            "match_kind": "regular_trade", "quantity_units": 1}
    events = [
        {"session": INTRADAY_ODD_LOT, "quantity_units": 120},
        {"venue": "OTC"},
        {"symbol": "MISSING"},
        {"match_kind": "trial"},
        {"price": "108.25"},
        {"quantity_units": 0},
        {},
        {},
    ]
    source["events"] = [
        {**base, **event, "id": f"trade-{i}", "at": f"2026-12-08T09:00:0{i}+08:00"}
        for i, event in enumerate(events)
    ]
    scenario.write_text(json.dumps(source), encoding="utf-8")
    output = cli("replay", "evaluate", "--plan", str(plan), "--target", str(target),
                 "--scenario", str(scenario), "--json")
    assert output.returncode == 0, output.stdout
    replay = json.loads(output.stdout)
    ignored = [row["reason"] for row in replay["trace"] if row["kind"] == "ignored_quote"]
    assert ignored == ["wrong_market_stream"] * 3 + [
        "ineligible_session_or_match", "off_tick_quote", "invalid_trade_volume",
    ]
    assert replay["positions"] == {"DEMO_A": 1000}
    assert replay["orders"][0]["remaining_shares"] == 1000
    assert replay["broker_mutations"] == 0
