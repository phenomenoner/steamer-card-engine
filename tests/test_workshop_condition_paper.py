from decimal import Decimal

import pytest

from steamer_card_engine.offline_replay import Order
from steamer_card_engine.workshop_condition_paper import ConditionPaper


def make(card="touch", **kwargs):
    return ConditionPaper("plan", "2026-12-09", ["錄檔-A"], card,
                          {"price": "100", "lots": "2", "quantity": "3"}, **kwargs)


def quote(price="100", lots=1):
    return {"錄檔-A": {"price": price, "lots": lots}}


def test_trigger_reserves_full_order_and_later_quotes_fill_in_whole_lots():
    paper = make()
    paper.feed("09:00", quote())
    state = paper.snapshot()
    assert state["outcome"] == "working"
    assert state["cash"] == "10000000"
    assert state["reserved_cash"] == "200000"
    assert state["positions"] == {}
    assert state["orders"][0]["remaining_shares"] == 2000
    paper.feed("09:00:01.250", quote(lots=1))
    state = paper.snapshot()
    assert state["positions"] == {"錄檔-A": 1000}
    assert state["reserved_cash"] == "100000"
    assert state["orders"][0]["state"] == "partially_filled"
    paper.feed("09:00:02", quote(lots=1))
    state = paper.snapshot()
    assert state["outcome"] == "filled"
    assert state["positions"] == {"錄檔-A": 2000}
    assert state["cash"] == "9800000"
    assert state["reserved_cash"] == "0"


def test_volume_gate_and_insufficient_cash():
    paper = make("volume", cash="199999")
    paper.feed("09:00", quote(lots=2))
    assert paper.snapshot()["outcome"] == "awaiting-trigger"
    paper.feed("09:01", quote(lots=3))
    state = paper.snapshot()
    assert state["outcome"] == "insufficient"
    assert state["orders"] == []
    assert state["reserved_cash"] == "0"
    assert any(event["kind"] == "risk_denied" for event in state["audit"])


def test_shared_match_volume_and_price_limit():
    paper = make()
    paper.feed("09:00", quote())
    symbol = paper.alias["錄檔-A"]
    paper.replay.orders["other"] = Order("other", "other", symbol, "buy", Decimal("100"), 1000)
    paper.feed("09:01", quote("101", 5))
    assert paper.snapshot()["positions"] == {}
    paper.feed("09:02", quote("100", 2))
    orders = paper.snapshot()["orders"]
    assert [order["remaining_shares"] for order in orders] == [0, 1000]
    assert paper.snapshot()["positions"] == {"錄檔-A": 2000}


def test_zero_volume_and_session_do_not_trigger_and_time_is_monotonic():
    paper = make()
    paper.feed("08:59", quote())
    paper.feed("09:00", quote(lots=0))
    assert paper.snapshot()["outcome"] == "awaiting-trigger"
    with pytest.raises(ValueError):
        paper.feed("08:59", quote())
    with pytest.raises(ValueError):
        make().feed("09:00", quote(lots=1.5))
