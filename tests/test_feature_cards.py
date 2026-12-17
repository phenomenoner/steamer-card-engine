from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.feature_cards import condition_card, moving_average_card, odd_lot_card

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/offline/tw-feature-cards.json"


def fixture():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_eight_conditions_and_resource_guard():
    case = fixture()["condition"]
    result = condition_card(case)
    assert len(result["observations"]) == 8 and result["signal"] == "triggered"
    assert result["paper_intent"] == "preview"
    case["paper_resource_available"] = False
    result = condition_card(case)
    assert result["signal"] == "triggered" and result["paper_intent"] == "blocked_resource"


def test_nested_unknown_stream_staleness_and_three_valued_or():
    case = fixture()["condition"]
    case["observations"]["o4"]["observed_at"] = "2026-12-08T09:29:00+08:00"
    result = condition_card(case)
    assert result["signal"] == "unknown" and result["paper_intent"] == "none"
    assert result["observations"][4]["reason"] == "stale_data"
    case["observations"]["o4"]["stream"] = "A.board"
    assert condition_card(case)["observations"][4]["reason"] == "different_stream"
    del case["observations"]["o4"]
    assert condition_card(case)["observations"][4]["reason"] == "missing_data"
    case = fixture()["condition"]
    del case["observations"]["o0"]
    assert condition_card(case)["signal"] == "triggered"
    case["observations"]["o4"]["available_at"] = "2026-12-08T09:30:01+08:00"
    assert condition_card(case)["signal"] == "unknown"


def test_condition_node_and_depth_budget():
    case = fixture()["condition"]
    case["max_nodes"] = 10
    with pytest.raises(ValueError, match="CONDITION_BUDGET_EXCEEDED"):
        condition_card(case)
    case["max_nodes"] = 16
    case["max_depth"] = 2
    with pytest.raises(ValueError, match="CONDITION_BUDGET_EXCEEDED"):
        condition_card(case)


def test_odd_lot_isolated_and_eligibility():
    case = fixture()["odd_lot"]
    result = odd_lot_card(case)
    assert result["observations"][0]["reason"] == "different_stream"
    assert result["observations"][1]["signal"] is True
    assert result["paper_intents"][0]["paper_intent"] == "preview"
    case["fixture"]["events"][1]["session"] = "TW_REGULAR_BOARD_LOT"
    result = odd_lot_card(case)
    assert result["signal"] == "not_triggered"
    assert result["paper_intents"][0]["paper_intent"] == "none"
    case = fixture()["odd_lot"]
    case["fixture"]["events"][2]["shares"] = 1000
    result = odd_lot_card(case)
    assert result["paper_intents"][0]["eligibility_reason"] == "odd_lot_requires_1_to_999_shares"
    assert result["paper_intents"][0]["paper_intent"] == "none"


def test_ma_warmup_cross_unfinished_stale_and_availability():
    case = fixture()["moving_average"]
    result = moving_average_card(case)
    assert result["signal"] == "triggered" and result["paper_intent"] == "preview"
    assert result["observations"][-1]["reason"] == "unfinished_bar"
    short = deepcopy(case)
    short["bars"] = short["bars"][:2]
    assert moving_average_card(short)["reason"] == "insufficient_warmup"
    stale = deepcopy(case)
    stale["at"] = "2026-12-08T09:32:00+08:00"
    assert moving_average_card(stale)["reason"] == "stale_bars"
    unavailable = deepcopy(case)
    unavailable["bars"][2]["available_at"] = "2026-12-08T09:31:00+08:00"
    assert moving_average_card(unavailable)["reason"] == "unavailable_bars"
    gap = deepcopy(case)
    gap["bars"].pop(1)
    gap["bars"].insert(0, {"end_at": "2026-12-08T09:26:00+08:00", "available_at": "2026-12-08T09:26:00+08:00", "closed": True, "close": "10"})
    assert moving_average_card(gap)["reason"] == "bar_gap"
    case["direction"] = "down"
    assert moving_average_card(case)["signal"] == "not_triggered"
    for bar, value in zip(case["bars"][:3], ("10", "11", "9"), strict=True):
        bar["close"] = value
    assert moving_average_card(case)["signal"] == "triggered"


def test_cli_machine_results():
    proc = subprocess.run([sys.executable, "-m", "steamer_card_engine.feature_cards", str(EXAMPLE)], capture_output=True, text=True)
    assert proc.returncode == 0
    result = json.loads(proc.stdout)
    assert result["broker_mutations"] == 0
    assert result["condition"]["signal"] == result["odd_lot"]["signal"] == result["moving_average"]["signal"] == "triggered"
    proc = subprocess.run([sys.executable, "-m", "steamer_card_engine.feature_cards", "missing.json"], capture_output=True, text=True)
    assert proc.returncode == 2 and json.loads(proc.stdout)["status"] == "invalid"
