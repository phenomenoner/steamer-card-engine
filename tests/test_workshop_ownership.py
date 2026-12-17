import pytest

from steamer_card_engine.workshop_ownership import PaperOwnership, select_positions


def test_typed_origin_overrides_display_and_deduplicates_fills():
    opening = {"symbol": "2330", "lots": 2, "basis": "600", "round": "今天成交",
               "origin": "opening"}
    fill = {"symbol": "2330", "lots": 1, "basis": "601", "round": "舊名稱",
            "origin": "confirmed_fill", "fill_id": "f1"}
    assert select_positions([opening, fill, dict(fill)], intraday_only=True) == [fill]
    assert select_positions([opening, fill, dict(fill)], intraday_only=False) == [opening, fill]
    with pytest.raises(ValueError, match="conflicting fill_id"):
        select_positions([fill, {**fill, "lots": 2}], intraday_only=True)
    with pytest.raises(ValueError, match="fill_id"):
        select_positions([{k: v for k, v in fill.items() if k != "fill_id"}], intraday_only=True)
    with pytest.raises(ValueError, match="origin"):
        select_positions([{**opening, "origin": "quote"}], intraday_only=False)


def test_partial_fill_cancel_and_late_fill_keep_unknown_reserved():
    owner = PaperOwnership("2330", "depth", "order-1", 5)
    identity = {"symbol": "2330", "strategy": "depth", "order_id": "order-1"}
    assert owner.snapshot()["remaining_lots"] == 5
    assert owner.observe_fill(**identity, fill_id="f1", lots=1)
    assert owner.observe_fill(**identity, fill_id="f1", lots=1)
    assert owner.observe_cancel(**identity, event_id="c1", lots=2)
    assert owner.observe_cancel(**identity, event_id="c1", lots=2)
    assert owner.snapshot()["remaining_lots"] == 2
    assert owner.snapshot()["inflight"] is True
    assert owner.observe_fill(**identity, fill_id="late", lots=2)
    assert owner.snapshot() == {**identity, "quantity": 5, "filled_lots": 3,
                                "cancelled_lots": 2, "remaining_lots": 0,
                                "inflight": False}


def test_foreign_and_invalid_observations_cannot_change_ownership():
    owner = PaperOwnership("2330", "depth", "order-1", 3)
    identity = {"symbol": "2330", "strategy": "depth", "order_id": "order-1"}
    assert not owner.observe_fill(**{**identity, "order_id": "other"}, fill_id="f", lots=3)
    assert not owner.observe_cancel(**{**identity, "strategy": "other"}, event_id="c", lots=3)
    assert owner.snapshot()["remaining_lots"] == 3
    with pytest.raises(ValueError):
        owner.observe_fill(**identity, fill_id="", lots=1)
    with pytest.raises(ValueError):
        owner.observe_fill(**identity, fill_id="f", lots=True)
    owner.observe_fill(**identity, fill_id="f", lots=1)
    with pytest.raises(ValueError, match="conflicting"):
        owner.observe_fill(**identity, fill_id="f", lots=2)
    with pytest.raises(ValueError, match="exceeds"):
        owner.observe_cancel(**identity, event_id="c", lots=3)
    owner.observe_cancel(**identity, event_id="c", lots=1)
    with pytest.raises(ValueError, match="conflicting"):
        owner.observe_cancel(**identity, event_id="c2", lots=1)
    with pytest.raises(ValueError, match="exceeds"):
        owner.observe_fill(**identity, fill_id="f2", lots=2)
    assert owner.snapshot()["remaining_lots"] == 1
