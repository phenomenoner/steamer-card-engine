"""Strategy author checks. No credentials, user data, SDK, or live routing."""

import json
from copy import deepcopy
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from steamer_card_engine import smart_replay, superpy_contract, superpy_sim
from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.taiwan_market import move_stock_ticks
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA, builtin_decks, compile_batch
from steamer_card_engine.workshop_v3_runtime import (
    advance_simulation,
    control_simulation,
    new_simulation,
)
from steamer_card_engine.workshop_v4_cli import main
from steamer_card_engine.workshop_v4_contract import deck_document
from steamer_card_engine.workshop_verify import verify


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/offline/tw-entry-oco.json"


def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def check(graph):
    return verify(deck_document(graph, None))


@pytest.mark.parametrize(
    "price, ticks, target",
    [
        ("10", -2, "9.98"),
        ("10", 2, "10.10"),
        ("9.99", 2, "10.05"),
        ("100", -2, "99.8"),
        ("100", 2, "101"),
        ("99.9", 2, "100.5"),
    ],
)
def test_tick_boundaries(price, ticks, target):
    day = date(2026, 12, 9)
    result = move_stock_ticks(Decimal(price), ticks, "TWSE", day)
    assert result == Decimal(target)
    assert move_stock_ticks(result, -ticks, "TWSE", day) == Decimal(price)


def test_unmodified_strategy_runs_both_branches_and_preserves_inventory():
    graph = example()
    assert graph == next(g for g in builtin_decks() if g["id"] == "entry-oco")
    before = deepcopy(graph)
    proof = check(graph)
    assert graph == before and not proof["live"] and "evidence_id" not in proof
    assert proof["verdict"] == "passed" and proof == check(graph)
    cases = {c["id"]: c for c in proof["cases"]}
    assert set(cases) == {"no_signal", "no_fill", "hold", "take", "loss", "reversal"}
    assert len({c["source_hash"] for c in cases.values()} | {proof["baseline"]["source_hash"]}) == 7
    assert cases["no_signal"]["broker"]["submitted"] == 0
    assert cases["no_fill"]["broker"]["unreached"] == ["child"]
    assert cases["hold"]["net_lots_change"] == cases["reversal"]["net_lots_change"] == 1
    assert cases["reversal"]["result"]["order_trace"][-1]["status"] == "canceled"
    for name, branch in [("take", "停利"), ("loss", "停損")]:
        c = cases[name]
        assert c["result"]["decisions"]["child"]["branch"] == branch
        assert c["net_lots_change"] == 0 and c["broker"]["exec_reports"] == 2
    actual = proof["baseline"]["result"]
    child = actual["decisions"]["child"]
    assert Decimal(child["armed"]["basis"]) == 103  # limit 104, seeded position 100
    assert Decimal(child["armed"]["take"]) == 104
    assert Decimal(child["armed"]["loss"]) == 102
    assert child["trigger"]["at"] == "09:06"
    assert actual["fills"][-1]["at"] == "09:08"


@pytest.mark.parametrize("cursor", [6, 7, 8, 9])
def test_pause_rehydrate_and_resume_never_duplicates_orders(cursor):
    graph = example()
    data = superpy_sim.dataset(superpy_contract.SMART)
    profile = dict(
        schema=PROFILE_SCHEMA,
        id="check",
        name="恢復",
        source=data.source,
        account_mode="independent",
        sharing=False,
        instances=[dict(id="one", deck_id=graph["id"], deck_version=1)],
    )
    plan = compile_batch(profile, lambda *_: graph, data.info())
    initial = new_simulation(plan, data)
    expected = advance_simulation(plan, data, deepcopy(initial), 64)
    state = advance_simulation(plan, data, initial, cursor)
    state = control_simulation(plan, data, state, "pause")
    state = control_simulation(plan, data, json.loads(json.dumps(state)), "resume")
    end = advance_simulation(plan, data, state, 64)
    assert end["ledger"] == expected["ledger"]
    assert not end["brokerMutations"] and len(end["ledger"]["orders"]) == 2


def test_supported_shapes_use_types_and_effective_parameters():
    decks = {g["id"]: g for g in builtin_decks()}
    draft = deepcopy(decks["tw-c01"])
    draft["id"] = "my-gate"
    draft["cards"][1]["values"]["price"] = "108"
    proof = check(draft)
    assert proof["baseline"]["broker"]["unreached"] == ["entry"]
    assert proof["verdict"] == "passed"
    assert next(c for c in proof["cases"] if c["id"] == "entry")["broker"]["exec_reports"]
    draft["cards"][1]["values"].update(price="95", below="1")
    assert check(draft)["verdict"] == "passed"
    assert check(decks["tw-c04"])["verdict"] == "passed"
    assert check(decks["tw-c12"])["verdict"] == "passed"
    assert check(decks["tw-c11"])["verdict"] == "passed"
    assert check(decks["tw-c17"])["verdict"] == "passed"
    draft["cards"][1]["values"].update(price="200", below="0")
    proof = check(draft)
    assert proof["verdict"] == "incomplete" and proof["gaps"]
    assert draft["cards"][1]["values"]["price"] == "200"


def test_verifier_detects_a_wrong_branch(monkeypatch):
    original = smart_replay._exit

    def faulty(*args):
        branch = original(*args)
        return "停利" if branch == "停損" else branch

    monkeypatch.setattr(smart_replay, "_exit", faulty)
    proof = check(example())
    assert proof["verdict"] == "failed" and proof["failed"] == ["loss"]


def test_duplicate_child_and_multiple_lots_are_rejected():
    draft = example()
    draft["cards"][2]["values"]["lots"] = "2"
    with pytest.raises(ProgramError, match="一張"):
        check(draft)
    draft = example()
    draft["cards"].append(dict(id="extra", card="fillChild", values={"take": "105"}))
    wire = deepcopy(draft["connections"][-1])
    wire["to"]["card"] = "extra"
    draft["connections"].append(wire)
    with pytest.raises(ProgramError, match="獨占"):
        check(draft)


def test_cli_offline_needs_no_server_and_distinguishes_missing_proof(tmp_path, capsys):
    args = ["verify", "--offline", "--input"]
    assert main([*args, str(EXAMPLE)]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "passed"
    draft = example()
    path = tmp_path / "draft.json"
    draft["cards"][1]["values"]["price"] = "200"
    path.write_text(json.dumps(draft), encoding="utf-8")
    assert main([*args, str(path)]) == 2
    assert json.loads(capsys.readouterr().out)["gaps"]
    draft["cards"][2]["values"]["lots"] = "3"
    path.write_text(json.dumps(draft), encoding="utf-8")
    assert main([*args, str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "OCO_PARENT_REQUIRED"


def _branch_proof(name, **overrides):
    graph = next(d for d in builtin_decks() if d["id"] == name)
    for n in graph["cards"]:
        n["values"].update(overrides.get(n["id"], {}))
    return check(graph)


@pytest.mark.parametrize(
    "name,count",
    [
        ("entry-oco", 6),
        ("bubble", 4),
        ("tw-c01", 3),
        ("tw-c02", 3),
        ("tw-c03", 3),
        ("tw-c05", 5),
        ("tw-c06", 4),
        ("tw-c07", 4),
        ("tw-c08", 4),
        ("tw-c09", 4),
        ("tw-c10", 3),
        ("tw-c11", 4),
        ("tw-c04", 5),
        ("tw-c12", 7),
        ("tw-c13", 7),
        ("tw-c20", 2),
        ("tw-c21", 8),
    ],
)
def test_scenario_library_keeps_strategy_and_baseline(name, count):
    data = _branch_proof(name)
    assert data["verdict"] == "passed" and len(data["cases"]) == count
    assert all(c["source_hash"] != data["baseline"]["source_hash"] for c in data["cases"])
    assert all(not c["broker"]["live"] and not c["failed_checks"] for c in data["cases"])


def test_cross_instruments_require_actual_observed_and_submitted_symbols(monkeypatch):
    for key, target in [("tw-c10", "DEMO-B"), ("tw-c11", "DEMO-C")]:
        proof = _branch_proof(key, entry={"lots": "3"})
        assert proof["verdict"] == "passed"
        cases = {c["id"]: c for c in proof["cases"]}
        assert cases["observe_below"]["result"]["orders"] == 0
        if key == "tw-c11":
            assert cases["second_below"]["result"]["orders"] == 0
        split = cases["cross_split"]
        assert split["result"]["decisions"]["signal"]["trigger"]["symbol"] == "DEMO-A"
        assert split["result"]["order_trace"][0]["symbol"] == target
        assert [(r["symbol"], r["lots"]) for r in split["result"]["fills"]] == [
            (target, 1),
            (target, 2),
        ]
        assert cases["cross_missed"]["result"]["fills"] == []
        assert cases["cross_missed"]["result"]["order_trace"][0]["status"] == "canceled"

    original = smart_replay._condition

    def misroute(card, *args):
        result = original(card, *args)
        if card == "spider" and result:
            return result[0], "DEMO-A", result[2]
        return result

    monkeypatch.setattr(smart_replay, "_condition", misroute)
    proof = _branch_proof("tw-c11")
    assert proof["verdict"] == "failed"
    assert "target" in next(c for c in proof["cases"] if c["id"] == "cross_entry")["failed_checks"]


def test_basic_bubble_is_inventory_only_and_never_sells_more_than_the_remainder():
    cases = {c["id"]: c for c in _branch_proof("bubble")["cases"]}
    assert cases["bubble_hold"]["opening_lots"] == cases["bubble_hold"]["closing_lots"] == 2
    for name in ("bubble_loss", "bubble_take", "bubble_partial"):
        row = cases[name]
        assert row["net_lots_change"] == -2 and row["closing_lots"] == 0
        assert all(
            o["side"] == "sell" and o["symbol"] == "DEMO-A" for o in row["result"]["order_trace"]
        )
    orders = cases["bubble_partial"]["result"]["order_trace"]
    assert [(o["lots"], o["filled_lots"], o["status"]) for o in orders] == [
        (2, 1, "canceled"),
        (1, 1, "filled"),
    ]


def test_volume_and_price_gates_stay_distinct():
    for key in ("tw-c02", "tw-c05", "tw-c08"):
        cumulative = next(r for r in _branch_proof(key)["cases"] if r["id"] == "cumulative")
        assert cumulative["result"]["order_trace"][0]["at"] == "09:02"
        assert [s["volume"] for s in cumulative["steps"][:2]] == [5, 1]
    any_gate = {c["id"]: c for c in _branch_proof("tw-c09")["cases"]}
    for name, reason in (
        ("price_only", "價格"),
        ("volume_only", "累計量"),
        ("both_hit", "價格與累計量"),
    ):
        assert any_gate[name]["result"]["decisions"]["signal"]["trigger"]["branch"] == reason
    assert _branch_proof("tw-c03", signal={"below": "1", "percent": "3.1"})["verdict"] == "passed"


def test_fixtures_report_unsupported_thresholds_and_preflight_rejects_unavailable_end_of_day():
    for key, override in [
        ("tw-c10", {"signal": {"price": "130"}}),
        ("tw-c11", {"signal": {"second": "100"}}),
        ("tw-c06", {"exit": {"activation": "200"}}),
        ("tw-c07", {"exit": {"fall": "50"}}),
        ("tw-c09", {"signal": {"volume": "1"}}),
        ("tw-c03", {"signal": {"percent": "12"}}),
    ]:
        proof = _branch_proof(key, **override)
        assert proof["verdict"] == "incomplete" and proof["gaps"] and not proof["failed"]
    for key in ("tw-c20", "tw-c21"):
        with pytest.raises(ProgramError) as exc:
            _branch_proof(key, exit={"minute": "27"})
        assert exc.value.code == "SUPERPY_CLOCK_UNAVAILABLE"


def test_full_and_incremental_children_are_causally_distinct():
    for name, first, quantities in [("tw-c12", "09:04", [4]), ("tw-c13", "09:02", [1, 3])]:
        proof = _branch_proof(name, entry={"lots": "4"})
        assert proof["verdict"] == "passed"
        cases = {c["id"]: c for c in proof["cases"]}
        partial = cases["partial_expiry"]
        assert partial["closing_lots"] == (1 if name == "tw-c12" else 0)
        split = cases["split_entry"]["result"]
        assert split["decisions"]["child"]["activated_at"] == first
        assert [o["filled_lots"] for o in split["order_trace"] if o["side"] == "sell"] == quantities
        assert [o["filled_lots"] for o in cases["partial_exit"]["result"]["order_trace"]] == [
            4,
            1,
            3,
        ]
        assert cases["partial_exit"]["closing_lots"] == 0
    reverse = next(c for c in _branch_proof("tw-c04")["cases"] if c["id"] == "partial_reversal")
    assert reverse["opening_lots"] == 2 and reverse["closing_lots"] == 1
    assert reverse["broker"]["submitted"] == 1


@pytest.mark.parametrize("priority", ["0", "1"])
@pytest.mark.parametrize("minute", ["20", "21"])
def test_same_tick_time_priority_and_final_tick_no_fill(priority, minute):
    proof = _branch_proof("tw-c21", exit={"minute": minute, "priority": priority})
    assert proof["verdict"] == "passed"
    cases = {c["id"]: c for c in proof["cases"]}
    for key, price_side in [("clock_take", "停利"), ("clock_loss", "停損")]:
        row = cases[key]
        decision = row["result"]["decisions"]["exit"]
        assert decision["branch"] == ("時間" if priority == "1" else price_side)
        assert decision["trigger"]["at"] == "13:" + minute
        assert row["broker"]["submitted"] == 1
        assert row["closing_lots"] == (2 if minute == "21" else 0)


def test_impossible_branch_and_wrong_priority_are_distinguishable(monkeypatch):
    proof = _branch_proof("tw-c13", child={"take": "200"})
    assert proof["verdict"] == "incomplete" and proof["gaps"]
    original = smart_replay._exit

    def wrong_priority(node, card, p, frame, price, reset):
        return original(node, card, {**p, "priority": "1"}, frame, price, reset)

    monkeypatch.setattr(smart_replay, "_exit", wrong_priority)
    proof = _branch_proof("tw-c21")
    assert proof["verdict"] == "failed" and set(proof["failed"]) == {"clock_take", "clock_loss"}


def test_same_tick_uses_grid_on_both_sides_of_100():
    proof = _branch_proof("entry-oco", entry={"limit": "100.5"})
    take = next(c for c in proof["cases"] if c["id"] == "take")
    armed = take["result"]["decisions"]["child"]["armed"]
    assert (Decimal(armed["basis"]), Decimal(armed["take"]), Decimal(armed["loss"])) == (
        Decimal("100"),
        Decimal("101"),
        Decimal("99.8"),
    )
    assert proof["verdict"] == "passed"
