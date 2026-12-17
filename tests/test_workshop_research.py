import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_plan import blueprint_graph, compile_graph, default_deck
from steamer_card_engine.workshop_research import demo_bars, evaluate_bars


def plan(price="102", pool="liquidity", entry="touch"):
    deck = default_deck("conditions")
    if pool == "watchlist":
        deck["stages"][0] = {"card": "watchlist", "values": {"count": "1"}}
    if entry == "volume":
        deck["stages"][1] = {"card": "volume", "values": {"price": price, "quantity": "2", "lots": "1"}}
    else:
        deck["stages"][1]["values"]["price"] = price
    return compile_graph(blueprint_graph("conditions", deck))


def test_identity_selection_and_costs():
    data = demo_bars()
    one = evaluate_bars(plan(), data)
    assert one == evaluate_bars(plan(), data)
    two = evaluate_bars(plan("104"), data)
    assert one["input_fingerprint"] == two["input_fingerprint"]
    assert one["plan_id"] != two["plan_id"]
    assert one["selection"]["symbols"] == ["DEMO-A", "DEMO-B"]
    result = one["results"][0]
    assert result["status"] == "filled"
    assert result["fill_at"] == "2026-12-09T09:01:00+08:00"
    assert result["fill_price"] == "103.0515"
    assert result["gross_twd"] == "103051.5000"
    assert result["fee_twd"] == "146.8483875"
    assert result["buy_tax_twd"] == "0.0000"
    assert two["results"][0]["status"] == "no_signal"
    assert evaluate_bars(plan(pool="watchlist"), data)["selection"]["symbols"] == ["DEMO-A"]


def test_rejects_unsupported_plan_and_future_universe():
    with pytest.raises(ProgramError) as error:
        evaluate_bars(plan(entry="volume"), demo_bars())
    assert error.value.code == "UNSUPPORTED_RESEARCH_PLAN"
    data = demo_bars()
    data["bars"]["EXTRA"] = []
    with pytest.raises(ProgramError):
        evaluate_bars(plan(), data)


def test_delay_and_missing_next_bar_do_not_fill():
    data = demo_bars()
    data["bars"]["DEMO-A"][0]["available_at"] = "2026-12-09T09:01:30+08:00"
    assert evaluate_bars(plan(), data)["results"][0]["status"] == "data_not_available_before_next_open"
    data = demo_bars()
    bar = data["bars"]["DEMO-A"][1]
    bar.update({key: None for key in ("open", "high", "low", "close", "available_lots")})
    assert evaluate_bars(plan(), data)["results"][0]["status"] == "missing_next_bar"


def test_mixed_timing_and_cutoff():
    data = demo_bars()
    # No signal in the first close: a later close cannot fill at the earlier open.
    first, second = data["bars"]["DEMO-A"]
    first["close"] = "101"
    second["close"] = "103"
    assert evaluate_bars(plan(), data)["results"][0]["status"] == "no_next_bar"
    data["as_of"] = "2026-12-09T09:01:30+08:00"
    with pytest.raises(ProgramError):
        evaluate_bars(plan(), data)


def test_pool_availability_and_partial_costs():
    data = demo_bars()
    data["selection"]["observations"][0]["fields"]["volume"]["available_at"] = "2026-12-09T08:46:00+08:00"
    result = evaluate_bars(plan(), data)
    assert result["selection"]["symbols"] == ["DEMO-B"]
    data = demo_bars()
    graph = blueprint_graph("conditions", default_deck("conditions"))
    graph["cards"][1]["values"]["lots"] = "3"
    data["assumptions"]["buy_tax_bps"] = "10"
    result = evaluate_bars(compile_graph(graph), data)["results"][0]
    assert result["status"] == "partial_fill"
    assert result["filled_lots"] == 2
    assert result["buy_tax_twd"] == "206.1030"
