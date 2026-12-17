import pytest

from steamer_card_engine.workshop_market import WorkshopMarket


def test_freshness_is_per_symbol_and_stream_with_inclusive_boundary():
    market = WorkshopMarket()
    market.feed({"at": "09:00", "kind": "open", "quotes": {"A": {"price": 102, "lots": 0}},
                 "books": {"A": {"bid": 101, "ask": 102}, "B": {"bid": 69, "ask": 70}}})
    market.feed({"at": "09:01", "kind": "depth", "books": {"B": {"bid": 70, "ask": 71}}})
    assert market.quotes("09:02")["A"]["lots"] == 0
    assert market.coverage("09:02:00.000001", ["A", "B", "C"]) == {
        "A": {"quote": "stale", "book": "stale"},
        "B": {"quote": "missing", "book": "current"},
        "C": {"quote": "missing", "book": "missing"},
    }
    assert list(market.books("09:02:00.000001")) == ["B"]
    assert market.quotes("08:59") == {}


def test_reset_and_generation_clear_both_streams_and_ignore_late_frames():
    market = WorkshopMarket()
    data = {"quotes": {"A": {"price": 100, "lots": 1}},
            "books": {"A": {"bid": 99, "ask": 100}}}
    market.feed({"at": "09:00", "kind": "trade", "generation": 2, **data})
    market.feed({"at": "09:01", "kind": "depth", "generation": 3,
                 "books": {"B": {"bid": 1, "ask": 2}}})
    market.feed({"at": "09:02", "kind": "trade", "generation": 2, **data})
    market.feed({"at": "09:00:30", "kind": "trade", "generation": 3, **data})
    assert market.quotes("09:02") == {}
    assert set(market.books("09:02")) == {"B"}
    market.feed({"at": "09:02", "kind": "reset"})
    assert market.books("09:02") == {}
    market.feed({"at": "09:03", "kind": "trade", "generation": 2, **data})
    assert market.quotes("09:03") == {}


def test_invalid_observation_cannot_reuse_previous_value_and_one_sided_book_is_visible():
    market = WorkshopMarket()
    market.feed({"at": "09:00", "kind": "open", "quotes": {"A": {"price": 100, "lots": 0}}})
    market.feed({"at": "09:01", "kind": "trade", "quotes": {"A": {"price": "NaN", "lots": 1}},
                 "books": {"A": {"bid": 0, "ask": 101, "bids": [4], "asks": [2]}}})
    assert market.quotes("09:01") == {}
    assert market.books("09:01")["A"]["bid"] is None
    market.feed({"at": "09:02", "kind": "trade", "quotes": {"A": {"price": 99, "lots": -1}}})
    assert market.coverage("09:02", ["A"])["A"]["quote"] == "missing"


def test_trial_is_excluded_and_returned_values_are_isolated():
    market = WorkshopMarket()
    book = {"bid": 99, "ask": 100, "bids": [1], "asks": [2]}
    market.feed({"at": "09:00", "kind": "depth", "books": {"A": book}})
    book["bids"].append(9)
    snapshot = market.books("09:00")
    snapshot["A"]["bids"].append(8)
    market.feed({"at": "09:01", "kind": "depth", "trial": True,
                 "books": {"A": {"bid": 98, "ask": 99}}})
    assert market.books("09:01")["A"]["bids"] == [1]


@pytest.mark.parametrize("clock", ["9:00", "09:60", "09:00:00+08:00", "24:00", "09:00:00.1234567"])
def test_invalid_clocks_are_rejected(clock):
    with pytest.raises(ValueError):
        WorkshopMarket().quotes(clock)
