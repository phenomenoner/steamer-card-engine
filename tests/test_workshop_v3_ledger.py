import json
from copy import deepcopy

import pytest

from steamer_card_engine.workshop_v3_ledger import (
    cancel, create_ledger, fill, positions_for, seed_positions, snapshot, submit,
)


def order(id, instance, side, lots=1, price="10"):
    return {"id": id, "instance": instance, "symbol": "2330", "side": side,
            "lots": lots, "price": price, "at": "t0"}


def test_shared_inventory_and_cash_are_owned_and_reserved_once():
    ledger = create_ledger("shared", ["a", "b"], "20000")
    seed_positions(ledger, [{"symbol": "2330", "lots": 3, "basis": "8"}],
                   [{"instance": "a", "symbol": "2330", "lots": 1}])
    assert positions_for(ledger, "a")[0]["lots"] == 1
    assert positions_for(ledger, "b") == []
    with pytest.raises(ValueError):
        submit(ledger, order("b-sell", "b", "sell"))
    submit(ledger, order("a-sell", "a", "sell"))
    with pytest.raises(ValueError):
        submit(ledger, order("a-sell2", "a", "sell"))
    submit(ledger, order("a-buy", "a", "buy", 2))
    with pytest.raises(ValueError):
        submit(ledger, order("b-buy", "b", "buy"))
    assert snapshot(ledger)["accounts"]["shared"]["reserved_cash"] == "20000"


def test_fills_cancels_retries_and_json_restart():
    ledger = create_ledger("independent", ["a", "b"], "50000")
    seed_positions(ledger, [{"symbol": "2330", "lots": 2, "basis": "8"}], [])
    assert positions_for(ledger, "b")[0]["lots"] == 2
    original = order("o", "a", "buy", 3)
    submit(ledger, original)
    ledger = json.loads(json.dumps(ledger))
    first = fill(ledger, "o", "f", 1, "9", "t1")
    assert first["remaining_lots"] == 2
    assert fill(ledger, "o", "f", 1, "9", "t1") == first
    saved = deepcopy(ledger)
    with pytest.raises(ValueError):
        fill(ledger, "o", "f", 1, "8", "t1")
    with pytest.raises(ValueError):
        fill(ledger, "o", "f2", 1, "11", "t2")
    assert ledger == saved
    result = cancel(ledger, "o", "c", "t3")
    assert cancel(ledger, "o", "c", "t3") == result
    assert result["status"] == "canceled"
    assert snapshot(ledger)["accounts"]["a"]["cash"] == "41000"
    assert snapshot(ledger)["accounts"]["a"]["reserved_cash"] == "0"
    assert positions_for(ledger, "a")[0]["lots"] == 3
    assert positions_for(ledger, "b")[0]["lots"] == 2


def test_short_cover_and_atomic_seed_rejections():
    ledger = create_ledger("shared", ["a", "b"], "100000")
    before = deepcopy(ledger)
    with pytest.raises(ValueError):
        seed_positions(ledger, [{"symbol": "2330", "lots": 1, "basis": "10"}],
                       [{"instance": "a", "symbol": "2330", "lots": 2}])
    assert ledger == before
    submit(ledger, order("s", "a", "short", 2))
    fill(ledger, "s", "f", 2, "11", "t1")
    with pytest.raises(ValueError):
        submit(ledger, order("bad", "b", "cover"))
    submit(ledger, order("c", "a", "cover", 2))
    fill(ledger, "c", "f2", 1, "9", "t2")
    assert positions_for(ledger, "a")[0]["lots"] == 1
    assert snapshot(ledger)["accounts"]["shared"]["cash"] == "113000"


def test_amend_reservations_replay_and_atomic_failures():
    from steamer_card_engine.workshop_v3_ledger import amend

    ledger = create_ledger("shared", ["a", "b"], "50000")
    original = order("o", "a", "buy", 3)
    submit(ledger, original)
    fill(ledger, "o", "f", 1, "9", "t1")
    before = deepcopy(ledger)
    with pytest.raises(ValueError):
        amend(ledger, "o", "bad", "30", "t2")
    assert ledger == before
    amended = amend(ledger, "o", "am", "15", "t2")
    assert amended["price"] == "15" and amended["filled_lots"] == 1
    assert ledger["accounts"]["shared"]["reserved_cash"] == "30000"
    assert amend(ledger, "o", "am", "15", "t2") == amended
    assert submit(ledger, original) == amended
    before = deepcopy(ledger)
    with pytest.raises(ValueError):
        amend(ledger, "o", "am", "14", "t2")
    with pytest.raises(ValueError):
        amend(ledger, "o", "nan", "NaN", "t2")
    assert ledger == before
    cancel(ledger, "o", "c", "t3")
    with pytest.raises(ValueError):
        amend(ledger, "o", "late", "1", "t4")


def test_allocate_only_unreserved_shared_lots_and_preserves_basis():
    from steamer_card_engine.workshop_v3_ledger import allocate

    ledger = create_ledger("shared", ["a", "b"], "50000")
    seed_positions(ledger, [{"symbol": "2330", "lots": 4, "basis": "8"}],
                   [{"instance": "a", "symbol": "2330", "lots": 2}])
    submit(ledger, order("sell", "a", "sell"))
    before = deepcopy(ledger)
    with pytest.raises(ValueError):
        allocate(ledger, "b", "2330", 2, "bad", "t1", from_instance="a")
    assert ledger == before
    result = allocate(ledger, "b", "2330", 1, "x", "t1", from_instance="a")
    assert allocate(ledger, "b", "2330", 1, "x", "t1", from_instance="a") == result
    allocate(ledger, "b", "2330", 2, "y", "t2")
    assert positions_for(ledger, "b") == [{"symbol": "2330", "lots": 3, "basis": "8", "side": "long"}]
    assert ledger["accounts"]["shared"]["cash"] == "50000"
    before = deepcopy(ledger)
    with pytest.raises(ValueError):
        allocate(ledger, "b", "2330", 1, "x", "t1")
    with pytest.raises(ValueError):
        allocate(ledger, "b", "2330", 1, "z", "t3")
    assert ledger == before
    with pytest.raises(ValueError):
        allocate(create_ledger("independent", ["a"], "0"), "a", "2330", 1, "z", "t")
