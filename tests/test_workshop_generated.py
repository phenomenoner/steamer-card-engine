"""Check generated scenarios against the simulator and realistic faulty variants."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from steamer_card_engine import smart_replay, workshop_v3_runtime
from steamer_card_engine.workshop_batch_verify import SCHEMA, verify_document
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA, builtin_decks
from steamer_card_engine.workshop_v4_contract import deck_document
from steamer_card_engine.workshop_verify import verify

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/offline/workshop-v4-generated.json"


def draft():
    return json.loads(EXAMPLE.read_bytes())


def graph(name):
    return next(g for g in builtin_decks() if g["id"] == name)


def check(g):
    return verify(deck_document(g, None))


def single(g, overrides=None):
    return {
        "schema": SCHEMA,
        "profile": dict(
            schema=PROFILE_SCHEMA,
            id="experimental",
            name="自組測試",
            account_mode="independent",
            source="superpy-sim",
            sharing=True,
            instances=[
                dict(
                    id="my-unit",
                    deck_id=g["id"],
                    deck_version=g["version"],
                    overrides=overrides or {},
                )
            ],
        ),
        "decks": [g],
    }


def by_name(proof, name):
    return next(c for c in proof["cases"] if c["id"] == name)


def test_all_superpy_templates_get_automatic_cases_without_probes():
    # Independent of the examples/ folder. These are the 33 supported default
    # graphs; a newly supported built-in needs a result here as well.
    graphs = [g for g in builtin_decks() if g["id"] != "depth"]
    assert len(graphs) == 33
    for g in graphs:
        proof = check(g)
        assert proof["verdict"] == "passed", (g["id"], proof["gaps"], proof["failed"])
        assert not proof["live"] and not proof["gaps"]
        cases = proof["cases"]
        assert 2 <= len(cases) <= proof["generator"]["max_cases"]
        assert len({c["id"] for c in cases}) == len(cases)
        assert len({c["source_hash"] for c in cases}) > 1
        assert all(not c["failed_checks"] for c in cases)


def test_unseen_graph_follows_connections_and_respects_effective_parameters():
    g = draft()
    before = deepcopy(g)
    proof = check(g)
    assert proof["verdict"] == "passed" and g == before
    assert proof["generator"]["nodes"]["log"]["inputs"] == {"upstream": "watch"}
    cross = by_name(proof, "ma_cross")
    assert cross["result"]["fills"][0]["at"] == "09:07"
    assert cross["result"]["observations"]["watch"]["alerts"][0]["at"] == "09:06"
    assert not by_name(proof, "ma_gap")["result"]["orders"]
    assert by_name(proof, "ma_gap")["result"]["observations"]["watch"]["alerts"]
    g["id"] = "unknown-synthetic"
    g["name"] = "自訂版本"
    g["cards"].reverse()
    g["connections"].reverse()
    for card in g["cards"]:
        card["id"] = "prefix-" + card["id"]
    for wire in g["connections"]:
        for side in ("from", "to"):
            wire[side]["card"] = "prefix-" + wire[side]["card"]
    payload = single(
        g,
        {
            "prefix-cross": {"period": "2", "below": "1"},
            "prefix-watch": {"price": "99.9"},
            "prefix-accumulate": {"lots": "3", "limit": "101"},
        },
    )
    batch = verify_document(payload)
    assert batch["verdict"] == "passed" and batch["probe_verdict"] is None
    row = by_name(batch["members"][0], "ma_cross")
    assert row["expected"]["order_times"] == ["09:03"]
    assert row["result"]["fills"][0]["lots"] == 3
    assert row["result"]["decisions"]["prefix-cross"]["trigger"]["branch"] == "收線下穿均線"
    assert row["result"]["observations"]["prefix-log"]["journal_from"] == "prefix-watch"
    assert verify_document(batch["input"]) == batch


def test_two_independent_orders_are_explicitly_incomplete():
    g = draft()
    g["cards"].append(dict(id="second", card="limitBuy", values={"limit": "101", "lots": "1"}))
    g["connections"].append(
        {"from": {"card": "cross", "port": "signal"}, "to": {"card": "second", "port": "signal"}}
    )
    result = check(g)
    assert result["verdict"] == "incomplete" and not result["cases"]
    assert "多個獨立委託" in result["gaps"][0]


def test_renaming_and_rewiring_repeated_notice_cards():
    g = graph("tw-c23")
    g["id"] = "two-pools"
    g["cards"].extend(
        [
            dict(
                id="tech",
                card="sectorPool",
                values=dict(count="1", industry="2", min="50", yVolume="1200"),
            ),
            dict(id="notice2", card="priceNotice", values=dict(price="70", cooldown="120")),
        ]
    )
    g["connections"].append(
        {"from": {"card": "tech", "port": "pool"}, "to": {"card": "notice2", "port": "pool"}}
    )
    proof = check(g)
    assert proof["verdict"] == "passed"
    facts = by_name(proof, "alert_cooldown")["result"]["observations"]
    assert facts["tech"]["pool"] == ["DEMO-B"]
    assert {r["symbol"] for r in facts["notice2"]["alerts"]} == {"DEMO-B"}
    assert {r["symbol"] for r in facts["alert"]["alerts"]} == {"DEMO-A"}
    g["connections"][0]["from"]["card"] = "tech"
    g["connections"][1]["from"]["card"] = "pool"
    result = check(g)
    assert result["verdict"] == "incomplete"
    assert any("alert" in msg for msg in result["gaps"])


@pytest.mark.parametrize("name", ["tw-c14", "tw-c15", "tw-c16", "tw-c17", "tw-c18", "tw-c19"])
def test_calendar_limits_and_absent_print(name):
    result = check(graph(name))
    missed = by_name(result, "missed_slot")
    assert missed["steps"][0]["volume"] == 0
    assert all(o["at"] != missed["steps"][0]["at"] for o in missed["result"]["order_trace"])
    if name in ("tw-c14", "tw-c15"):
        retry = by_name(result, "retry_after_miss")
        times = ["2026-12-09 09:04"] + (["2026-12-10 09:04"] if name == "tw-c15" else [])
        assert [o["at"] for o in retry["result"]["order_trace"]] == times
    if int(name[-2:]) <= 17:
        assert by_name(result, "calendar_closed")["result"]["orders"] == 0
    else:
        assert by_name(result, "outside_slots")["result"]["orders"] == 0


def test_wrong_day_is_not_hidden_by_matching_clock(monkeypatch):
    from steamer_card_engine import workshop_verify

    run = workshop_verify._run

    def corrupt(*args):
        proof = run(*args)
        for event in proof["result"]["order_trace"] + proof["result"]["fills"]:
            event["at"] = event["at"].replace("2026-12-10", "2026-12-12")
        return proof

    monkeypatch.setattr(workshop_verify, "_run", corrupt)
    result = check(graph("tw-c15"))
    assert result["verdict"] == "failed"
    # Both sessions print the same price. Only the timestamps are wrong.
    assert {"order_time", "fills"} == set(by_name(result, "retry_after_miss")["failed_checks"])


def test_repeated_notices_wrong_cooldown_are_detected(monkeypatch):
    alert = smart_replay._alert

    def faulty(node, p, *args):
        return alert(node, {**p, "cooldown": "0"}, *args)

    monkeypatch.setattr(smart_replay, "_alert", faulty)
    proof = check(graph("tw-c30"))
    assert (
        proof["verdict"] == "failed" and "alerts" in by_name(proof, "risk_events")["failed_checks"]
    )
    assert check(graph("tw-c23"))["failed"] == ["alert_cooldown"]


def test_static_membership_wrong_sort_detected_with_no_order(monkeypatch):
    receive = workshop_v3_runtime._bounded_pool

    def changed(*args):
        result = receive(*args)
        result["symbols"] = ["DEMO-A"]
        return result

    monkeypatch.setattr(workshop_v3_runtime, "_bounded_pool", changed)
    proof = check(graph("tw-c26"))
    case = by_name(proof, "pool_ranking")
    assert "pool" in case["failed_checks"] and not case["result"]["orders"]
    assert case["expected"]["observations"]["pool"]["pool"] == ["DEMO-B"]


def test_odd_preview_preserves_share_unit_and_catches_wrong_amount(monkeypatch):
    g = graph("tw-c22")
    g["cards"][0]["values"]["shares"] = "999"
    result = check(g)
    positive = by_name(result, "odd_preview")
    assert positive["result"]["observations"]["preview"]["preview_shares"] == 999
    assert not positive["result"]["orders"]
    assert (
        by_name(result, "odd_board_only")["result"]["observations"]["preview"]["preview_shares"]
        == 0
    )
    evaluate = smart_replay._odd

    def wrong(day, frame, p):
        return evaluate(day, frame, {**p, "shares": "1"})

    monkeypatch.setattr(smart_replay, "_odd", wrong)
    result = check(g)
    assert "preview_shares" in by_name(result, "odd_preview")["failed_checks"]


@pytest.mark.parametrize("period,direction", [("2", "0"), ("5", "1"), ("10", "0"), ("10", "1")])
def test_average_warmup_and_missing_bar(period, direction):
    g = graph("tw-c24")
    g["cards"][1]["values"].update(period=period, below=direction)
    proof = check(g)
    assert proof["verdict"] == "passed"
    assert (
        by_name(proof, "ma_cross")["result"]["order_trace"][0]["at"] == f"09:{int(period) + 1:02d}"
    )
    assert not by_name(proof, "ma_opposite")["result"]["orders"]
    assert not by_name(proof, "ma_gap")["result"]["orders"]


def test_volume_entry_needs_one_print_and_confirms_partial_expiry():
    g = graph("conditions")
    g["id"] = "my-volume"
    g["cards"][1].update(card="volume", values={"price": "103", "lots": "3", "quantity": "4"})
    result = check(g)
    assert result["verdict"] == "passed"
    assert not by_name(result, "small_print")["result"]["orders"]
    assert by_name(result, "partial_expiry")["result"]["filled_lots"] == 1


@pytest.mark.parametrize("parent", ["tw-c02", "tw-c03", "tw-c05", "tw-c08", "tw-c09", "tw-c24"])
@pytest.mark.parametrize("child", ["ocoChild", "fullChild", "fillChild"])
def test_signal_and_child_cases_compose_without_a_deck_recipe(parent, child):
    g = graph(parent)
    g["id"] = "my-new-graph"
    buyer = next(n for n in g["cards"] if n["card"] == "limitBuy")
    buyer["values"]["lots"] = "1" if child == "ocoChild" else "3"
    g["cards"].append(
        {
            "id": "custom-exit",
            "card": child,
            "values": {"takeTicks": "2", "lossTicks": "3"}
            if child == "ocoChild"
            else {"take": "104"},
        }
    )
    g["connections"].append(
        {
            "from": {"card": buyer["id"], "port": "order"},
            "to": {"card": "custom-exit", "port": "order"},
        }
    )
    proof = check(g)
    assert proof["verdict"] == "passed", (proof["failed"], proof["gaps"])
    if child == "ocoChild":
        take = by_name(proof, "take")
        assert take["result"]["decisions"]["custom-exit"]["branch"] == "停利"
        assert by_name(proof, "loss")["result"]["decisions"]["custom-exit"]["branch"] == "停損"
        assert by_name(proof, "reversal")["closing_lots"] == 1
        if parent == "tw-c24":
            assert take["expected"]["order_times"] == ["09:04", "09:06"]
    else:
        assert by_name(proof, "partial_expiry")["closing_lots"] == int(child == "fullChild")
        assert by_name(proof, "partial_exit")["closing_lots"] == 0


def test_bounded_observer_paths_report_truncation():
    g = graph("tw-c23")
    for i in range(6):
        g["cards"].append(
            dict(id=f"note-{i}", card="priceNotice", values=dict(price=str(95 + i), cooldown="60"))
        )
        g["connections"].append(
            {"from": {"card": "pool", "port": "pool"}, "to": {"card": f"note-{i}", "port": "pool"}}
        )
    proof = check(g)
    assert len(proof["cases"]) == proof["generator"]["max_cases"]
    assert proof["verdict"] == "incomplete" and proof["gaps"]


def test_generation_uses_the_actual_calendar_and_batch_parameters():
    g = graph("tw-c17")
    g["id"] = "my-calendar"
    report = verify_document(
        single(
            g, {"calendar": {"days": "2"}, "schedule": {"target": "7", "daily": "3", "batch": "2"}}
        )
    )
    assert report["verdict"] == "passed"
    row = by_name(report["members"][0], "schedule_fill")
    assert row["expected"]["observations"]["calendar"]["calendar"] == ["2026-12-09", "2026-12-10"]
    assert [o["lots"] for o in row["result"]["order_trace"]] == [2, 2]
    assert all(o["at"] < "2026-12-11" for o in row["result"]["order_trace"])
