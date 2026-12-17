"""No SDK, credentials or exchange calls. Exercise the real author/batch paths."""

from copy import deepcopy
import json

import pytest

from steamer_card_engine import superpy_contract as rules
from steamer_card_engine import superpy_sim as sim
from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_v3_api import WorkshopService
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA, builtin_decks, compile_batch, card_catalog
from steamer_card_engine.workshop_v3_runtime import new_simulation, advance_simulation, control_simulation
from steamer_card_engine.workshop_v4_contract import deck_document, preview_suggestion, SUGGESTION

DECKS = {g["id"]: g for g in builtin_decks()}


def batch(*names, overrides=None, source=rules.SMART):
    d = sim.dataset(source)
    profile = dict(
        schema=PROFILE_SCHEMA,
        id="basket",
        name="本機",
        source=source,
        account_mode="independent",
        sharing=True,
        instances=[
            dict(id=f"item{i}", deck_id=n, deck_version=1, overrides=overrides or {}) for i, n in enumerate(names)
        ],
    )
    p = compile_batch(profile, lambda key, _: DECKS[key], d.info())
    return p, d, new_simulation(p, d)


@pytest.mark.parametrize("name", [k for k in DECKS if k != "depth"])
def test_all_supported_decks_take_the_adapter_path(name):
    graph = DECKS[name]
    compiled = deck_document(graph, None)
    p, d, s = batch(name, source=compiled["broker"]["source"])
    assert p["members"][0]["broker"] == compiled["broker"]
    # The adapter must decode its own wire input instead of consuming the paper frame.
    assert not any("quotes" in f or "positions" in f for f in d.frames)
    mid = advance_simulation(p, d, s, 7)
    state = advance_simulation(p, d, json.loads(json.dumps(mid)), 64)
    wire = state["ledger"]["superpy"]
    projected = sim.evidence(state["ledger"])
    assert state["status"] == "completed" and not state["brokerMutations"]
    assert projected["quotes"] > 0 and projected["inventory_rows"] == 2
    proof = WorkshopService._exercise(None, graph, adapter=True, include_result=True)
    assert all(proof["broker"][k] == v for k, v in projected.items())
    assert projected["submitted"] == len(state["ledger"]["orders"]) == proof["result"]["orders"]
    assert not proof["broker"]["unreached"]
    if compiled["broker"]["mode"] == "cash_order":
        assert projected["submitted"] and projected["order_reports"] >= projected["submitted"]
        assert [r["row"]["DealQtyN"] for r in wire["reports"] if r["kind"] == "ExecReport"] == [
            f["lots"] for f in proof["result"]["fills"]
        ]
        assert all(
            o["request"]["odd_lot"] == "Common" and o["request"]["order_cond"] == "CASH"
            for o in wire["orders"].values()
        )
        assert bool(projected["exec_reports"]) == (name != "tw-c14")
    else:
        assert not wire["orders"] and not wire["reports"]
        if name == "tw-c22":
            assert wire["odd_quotes"] == 1 and proof["broker"]["mode"] == "odd_preview"
        else:
            assert state["instances"]["item0"]["nodes"]["alert"]["alerts"]


def test_rules_cover_each_card_and_unknown_services_fail_closed():
    catalog = card_catalog()
    assert {c["id"] for c in catalog if not c["superpy"]["supported"]} == {
        "shortPool",
        "imbalance",
        "short",
        "ownership",
        "cover",
    }
    assert not rules.card_info("futureCard", [])["supported"]
    assert not rules.card_info("touch", ["MissingFeed"])["supported"]
    for c in catalog:
        if c["superpy"]["supported"] and c["effect"] == "paper_order":
            assert {"Order", "OrderAcknowledgment", "ConfirmedFill"} <= set(c["superpy"]["requires"])


def denied(fn, code):
    with pytest.raises(ProgramError) as e:
        fn()
    assert e.value.code == code and e.value.path
    return e.value


def test_unsupported_short_is_not_silently_run_as_paper():
    denied(lambda: batch("depth"), "SUPERPY_UNSUPPORTED_CARD")
    denied(lambda: deck_document(DECKS["depth"], None), "SUPERPY_UNSUPPORTED_CARD")
    denied(lambda: batch("tw-c11", overrides={"pool": {"count": "1"}}), "SUPERPY_PAIR_REQUIRED")
    denied(lambda: batch("tw-c19", overrides={"schedule": {"start": "8"}}), "SUPERPY_SLOT_UNAVAILABLE")
    denied(lambda: batch("tw-c21", overrides={"exit": {"minute": "26"}}), "SUPERPY_CLOCK_UNAVAILABLE")


def test_preset_overrides_and_suggestions_recheck_order_price_not_threshold():
    invalid = {"entry": {"limit": "102.1"}}
    denied(lambda: batch("tw-c01", overrides=invalid), "SUPERPY_PRICE_STEP")
    p, _, _ = batch("tw-c01", overrides={"signal": {"price": "102.1"}})
    profile = p["profile"]
    instances = deepcopy(profile["instances"])
    instances[0]["overrides"] = invalid
    denied(
        lambda: preview_suggestion(
            {"schema": SUGGESTION, "instances": instances},
            profile,
            1,
            lambda key, _: dict(deck=DECKS[key], status="available"),
        ),
        "SUPERPY_PRICE_STEP",
    )


def test_cross_card_limits_survive_arbitrary_ids_and_composition():
    graph = deepcopy(DECKS["tw-c12"])
    graph["id"] = "custom"
    graph["cards"].append(dict(id="another", card="fillChild", values={"take": "105"}))
    graph["connections"].append(
        {"from": {"card": "entry", "port": "order"}, "to": {"card": "another", "port": "order"}}
    )
    denied(lambda: deck_document(graph, None), "SUPERPY_DUPLICATE_CHILD")
    graph = deepcopy(DECKS["tw-c01"])
    graph["cards"].append(deepcopy(DECKS["tw-c22"]["cards"][0]))
    denied(lambda: deck_document(graph, None), "SUPERPY_ODD_PREVIEW_ONLY")


def test_ledger_only_changes_from_confirmed_report_and_deduplicates_after_resume():
    p, d, s = batch("tw-c13")
    midway = advance_simulation(p, d, s, 6)
    book = midway["ledger"]
    (oid,) = book["orders"]
    assert book["orders"][oid]["filled_lots"] == 0
    assert not midway["instances"]["item0"]["nodes"]["child"].get("activated_at")
    state = advance_simulation(p, d, midway, 1)
    assert state["instances"]["item0"]["nodes"]["child"]["activated_at"] == "09:05"
    book = json.loads(json.dumps(state["ledger"]))
    row = next(r["row"] for r in book["superpy"]["reports"] if r["kind"] == "ExecReport")
    before = deepcopy(book)
    sim.receive(book, oid, row)
    for change in (
        dict(StockID="DEMO-B"),
        dict(Account="another"),
        dict(TradeDate="2026-01-01"),
        dict(OrdLot="4"),
        dict(MarketNoN=""),
        dict(PriceN="999"),
        dict(MarketNoN="new", SumQtyN=5),
    ):
        denied(lambda: sim.receive(book, oid, {**row, **change}), "SUPERPY_RECONCILE")
    assert book == before


def test_no_ack_no_fill_and_no_child(monkeypatch):
    p, d, s = batch("tw-c12")
    monkeypatch.setattr(sim.SimulatedOrder, "create_order", lambda self, **kw: None)
    denied(lambda: advance_simulation(p, d, s, 64), "SUPERPY_RECONCILE")
    assert not s["ledger"]["orders"]
    assert "activated_at" not in s["instances"]["item0"]["nodes"]["child"]


def test_price_amendment_and_cancel_are_confirmed_and_recoverable():
    p, d, s = batch("tw-c01")
    state = advance_simulation(p, d, s, 6)
    book = state["ledger"]
    (oid,) = book["orders"]
    denied(lambda: sim.amend(book, oid, "bad", "102.1", "09:04"), "SUPERPY_PRICE_STEP")
    sim.amend(book, oid, "change", "102.5", "09:04")
    state = control_simulation(p, d, state, "cancel_order", order_id=oid)
    state = advance_simulation(p, d, state, 64)
    assert [e["row"]["OrderFunc"] for e in state["ledger"]["superpy"]["reports"]] == [
        "New",
        "UpdatePrice",
        "Cancel",
    ]
    assert state["ledger"]["orders"][oid]["filled_lots"] == 0


def test_quote_groups_generation_trial_and_odd_isolation():
    decoder = sim.QuoteDecoder()

    def emit(kind, gen=1, **kw):
        fields = dict(
            datetime="09:04:00.855",
            data_type=kind,
            exchange="TWSE",
            symbol="DEMO-A",
            volume=2,
            total_volume=9,
            close=103,
            simtrade=0,
        )
        return decoder.feed({**fields, **kw}, day="2026-12-09", generation=gen)

    assert emit(3) is None
    assert not emit(2, simtrade=1)
    assert emit(2, exchange="TWSEOdd") == {"odd_price": "103", "shares": 2}
    assert emit(2, total_volume=999)["total"] == 9
    emit(3)
    assert "total" not in emit(2, 2)
    assert not emit(2, 1)
    assert "total" not in emit(2, 2, symbol="DEMO-B")
    assert sim.inventory([dict(Symbol="A", NETQTY0=2500, SALEQTY0=1500, AVG_PRICE0=20, local={})])[0]["lots"] == 1


def test_held_parent_does_not_arm_an_unfilled_child_and_shared_views_remain_independent():
    p, d, s = batch("tw-c12", "tw-c13")
    s = advance_simulation(p, d, s, 7)
    s = control_simulation(p, d, s, "hold_instance", instance="item0")
    s = advance_simulation(p, d, s, 64)
    assert s["ledger"]["orders"]
    assert all(
        o["scope"]["Account"] == s["ledger"]["orders"][k]["instance"]
        for k, o in s["ledger"]["superpy"]["orders"].items()
    )
    assert s["instances"]["item1"]["nodes"]["child"]["sold"] == 3
    assert not s["instances"]["item0"]["nodes"]["child"].get("sold")
    assert s["share_receipts"][0]["consumers"][1]["instance"] == "item1"


def test_no_gateway_call_if_no_budget_or_sellable_position(monkeypatch):
    _, _, state = batch("tw-c01")
    book = state["ledger"]
    order = dict(id="local", instance="item0", symbol="DEMO-A", price="100", at="09:15", lots=1)
    monkeypatch.setattr(
        sim.SimulatedOrder, "create_order", lambda *a, **kw: pytest.fail("unexpected gateway call")
    )
    with pytest.raises(ValueError, match="position unavailable"):
        sim.submit(book, dict(**order, side="sell"))
    with pytest.raises(ValueError, match="cash unavailable"):
        sim.submit(book, {**order, "lots": 99999, "side": "buy"})
    denied(lambda: sim.submit(book, {**order, "side": "buy", "at": "13:25"}, tif="IOC"), "SUPERPY_RECONCILE")
    denied(lambda: sim.read_frame(book, dict(at="09:01", quotes={})), "SUPERPY_RECONCILE")
    assert not book["superpy"]["reports"] and not book["orders"]


def test_auction_does_not_fill_a_late_ioc():
    p, d, s = batch("bubble", source=rules.BASIC)
    book = advance_simulation(p, d, s, 64)["ledger"]
    assert [r["row"]["ReportTimeN"] for r in book["superpy"]["reports"] if r["kind"] == "ExecReport"] == ["09:04"]


def test_spider_reacts_to_second_symbol_without_reusing_liquidity():
    from dataclasses import replace

    p, d, s = batch("tw-c11")
    frames = list(d.frames)
    i = next(i for i, f in enumerate(frames) if f["at"] == "09:04")
    frame = frames[i]
    ticks = frame["SWQuote"]
    at = "09:04:00.855"
    frames[i : i + 1] = [
        {**frame, "SWQuote": [t for t in ticks if t["symbol"] != "DEMO-B"]},
        {**frame, "at": at, "SWQuote": [dict(t, datetime=at) for t in ticks if t["symbol"] == "DEMO-B"]},
    ]
    d = replace(d, frames=tuple(frames))
    advance_simulation(p, d, s, i + 2)
    (order,) = s["ledger"]["orders"].values()
    assert order["symbol"] == "DEMO-C" and order["at"] == at and order["filled_lots"] == 0
    advance_simulation(p, d, s, 1)
    assert order["filled_lots"] == 1


def test_unreached_order_is_not_misreported_as_verified():
    draft = deepcopy(DECKS["tw-c01"])
    draft["cards"][1]["values"]["price"] = "200"
    receipt = WorkshopService._exercise(None, draft, adapter=True, include_result=True)["broker"]
    assert receipt["unreached"] == ["entry"] and receipt["submitted"] == 0


def test_no_cancel_or_amend_when_confirmation_missing(monkeypatch):
    p, d, s = batch("tw-c01")
    book = advance_simulation(p, d, s, 6)["ledger"]
    (oid,) = book["orders"]
    before = deepcopy(book)
    monkeypatch.setattr(sim.SimulatedOrder, "confirm_change", lambda *a, **kw: None)
    denied(lambda: sim.amend(book, oid, "change", "102.5", "09:04"), "SUPERPY_RECONCILE")
    denied(lambda: sim.cancel(book, oid, "cancel", "09:04"), "SUPERPY_RECONCILE")
    assert book == before


def test_intraday_timed_and_volume_author_decks_complete_the_supported_card_set():
    exit_graph = deepcopy(DECKS["bubble"])
    exit_graph["cards"][0]["card"] = "intraday"
    exit_graph["cards"][1].update(card="timed", values={"minute": "20"})
    entry_graph = deepcopy(DECKS["conditions"])
    entry_graph["cards"][1]["card"] = "volume"
    entry_graph["cards"][1]["values"]["quantity"] = "3"
    exercised = {node["card"] for name, deck in DECKS.items() if name != "depth" for node in deck["cards"]}
    for graph in (exit_graph, entry_graph):
        proof = WorkshopService._exercise(None, graph, adapter=True, include_result=True)
        assert proof["broker"]["submitted"] == 1 and proof["broker"]["exec_reports"] == 1
        exercised.update(node["card"] for node in graph["cards"])
    assert exercised == {c["id"] for c in card_catalog() if c["superpy"]["supported"]}
    exit_graph["cards"][1]["values"]["minute"] = "27"
    denied(lambda: deck_document(exit_graph, None), "SUPERPY_CLOCK_UNAVAILABLE")


def test_schedule_does_not_double_count_ticks_in_one_minute():
    from dataclasses import replace

    p, d, s = batch("tw-c17")
    frames = list(d.frames)
    index = next(i for i, f in enumerate(frames) if f["at"] == "09:04")
    tick = frames[index]
    at = "09:04:02.123"
    frames.insert(index + 1, {**tick, "at": at, "SWQuote": [dict(t, datetime=at) for t in tick["SWQuote"]]})
    repeated = replace(d, frames=tuple(frames))
    advance_simulation(p, repeated, s, 64)
    baseline = advance_simulation(p, d, new_simulation(p, d), 64)
    assert [row["lots"] for row in s["ledger"]["orders"].values()] == [
        row["lots"] for row in baseline["ledger"]["orders"].values()
    ]
