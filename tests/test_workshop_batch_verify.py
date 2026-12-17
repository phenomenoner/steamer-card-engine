"""The same SuperPy batch must be falsifiable from drafts and from saved operator plans."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from steamer_card_engine import workshop_batch_verify as verify
from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_batch_audit import audit, opening_positions
from steamer_card_engine.workshop_v3_plan import builtin_decks, normalize_profile
from steamer_card_engine.workshop_v4_cli import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/offline/workshop-v4-verify-batch.json"


def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def single(deck="tw-c13"):
    document = example()
    document["profile"]["instances"] = [dict(id="one", deck_id=deck, deck_version=1)]
    return document


def draft(deck="tw-c13"):
    return deepcopy(next(g for g in builtin_decks() if g["id"] == deck))


def test_batch_pins_effective_parameters_replays_once_per_tape_and_resumes():
    payload = example()
    original = deepcopy(payload)
    proof = verify.verify_document(payload)
    assert original == payload
    assert proof["live"] is False and proof["verdict"] == "passed"
    assert proof["case_count"] == 22 and len(proof["paths"]) == 15
    assert proof["baseline"]["resume_equal"] and not proof["baseline"]["failed_checks"]
    assert len({p["source_hash"] for p in proof["paths"]}) == len(proof["paths"])
    assert all(not p["failed_checks"] for p in proof["paths"])
    full, per_fill, timed = proof["members"]
    for m in (full, per_fill):
        assert int(m["effective"]["entry"]["lots"]) == 4
        assert not m["gaps"] and not m["failed"] and not m["differences"]
    assert full["flow_id"] != per_fill["flow_id"]
    assert int(timed["effective"]["exit"]["priority"]) == 1
    missed = [next(c for c in m["cases"] if c["id"] == "partial_expiry") for m in (full, per_fill)]
    assert missed[0]["source_hash"] == missed[1]["source_hash"]
    assert missed[0]["closing_lots"] == 1 and missed[1]["closing_lots"] == 0
    assert "evidence_id" not in proof and "run_id" not in proof
    payload["profile"]["instances"].reverse()
    assert verify.verify_document(payload) == proof


def test_shared_proof_distinguishes_equal_totals_with_different_fill_times_and_no_inventory():
    document = example()
    document["profile"]["account_mode"] = "shared"
    proof = verify.verify_document(document)
    assert proof["verdict"] == "incomplete"
    assert not any(m["failed"] for m in proof["members"])
    assert [m["differences"] for m in proof["members"]] == [0, 5, 8]
    row = next(r for r in proof["members"][1]["cases"] if r["id"] == "wait_child")
    assert row["shared_difference"] == ["activation", "fills"]
    assert row["isolated"]["filled_lots"] == row["result"]["filled_lots"] == 4
    assert [f["at"] for f in row["isolated"]["fills"]] == ["09:02"]
    assert [f["at"] for f in row["result"]["fills"]] == ["09:03", "09:04"]
    assert row["competition"] == {
        "kind": "liquidity",
        "symbol": "DEMO-A",
        "at": "09:02",
        "capacity": 4,
        "actual_lots": 0,
        "isolated_lots": 4,
        "peers": {"after-full": 4},
    }
    unfunded = proof["members"][2]
    assert unfunded["gaps"] and all(
        r["competition"]["kind"] == "allocation" for r in unfunded["cases"]
    )
    assert unfunded["cases"][0]["isolated"]["opening_lots"] == 2
    assert unfunded["cases"][0]["opening_lots"] == 0


def test_shared_positions_are_explicit_never_duplicated_or_assumed():
    doc = single("tw-c21")
    doc["profile"].update(
        account_mode="shared", allocations=[dict(instance="one", symbol="DEMO-A", lots=2)]
    )
    proof = verify.verify_document(doc)
    assert proof["verdict"] == "passed"
    assert all(c["opening_lots"] == 2 for c in proof["members"][0]["cases"])
    doc["profile"]["allocations"][0]["lots"] += 1
    with pytest.raises(ProgramError) as exc:
        verify.verify_document(doc)
    assert exc.value.code == "POSITION_ALLOCATION_REJECTED"


def test_shared_mode_alone_cannot_excuse_unexplained_branch_failure(monkeypatch):
    doc = single()
    doc["profile"]["account_mode"] = "shared"
    project = verify._summary

    def alter_only_batch(state, member):
        evidence = project(state, member)
        if "child" in evidence["result"]["decisions"]:
            evidence["result"]["decisions"]["child"]["activated_at"] = "00:00"
        return evidence

    monkeypatch.setattr(verify, "_summary", alter_only_batch)
    proof = verify.verify_document(doc)
    assert proof["verdict"] == "failed"
    member = proof["members"][0]
    assert member["failed"] and not member["differences"]
    assert any("activation" in r["failed_checks"] and r.get("isolated") for r in member["cases"])


def test_same_draft_twice_preserves_separate_effective_graphs_and_no_writes():
    doc = single("unpublished")
    graph = draft()
    graph["id"] = "unpublished"
    doc["decks"] = [graph]
    instances = doc["profile"]["instances"]
    instances.append({**instances[0], "id": "two", "overrides": {"entry": {"lots": "4"}}})
    before = deepcopy(doc)
    result = verify.verify_document(doc)
    assert result["verdict"] == "passed"
    first, second = result["members"]
    assert first["flow_id"] != second["flow_id"]
    assert first["effective"]["entry"]["lots"] != second["effective"]["entry"]["lots"]
    assert doc == before
    assert not any(g["id"] == "unpublished" for g in builtin_decks())


@pytest.mark.parametrize(
    "change,code",
    [
        (lambda d: d.update(decks=[draft()]), "DECK_CONFLICT"),
        (lambda d: d.update(decks=[draft("tw-c12")]), "UNUSED_DRAFT"),
        (lambda d: d.update(live=True), "UNKNOWN_FIELD"),
        (lambda d: d["profile"].update(source="synthetic"), "SUPERPY_SOURCE"),
        (lambda d: d["profile"]["instances"][0].update(deck_version=2), "UNKNOWN_DECK_VERSION"),
        (lambda d: d["profile"]["instances"][0].update(id="shared"), "RESERVED_INSTANCE"),
        (
            lambda d: d["profile"]["instances"][0].update(overrides={"missing": {}}),
            "UNKNOWN_OVERRIDE_NODE",
        ),
        (
            lambda d: d["profile"]["instances"][0].update(overrides={"entry": {"fake": 0}}),
            "UNKNOWN_OVERRIDE_FIELD",
        ),
    ],
)
def test_invalid_draft_refused_before_any_replay(change, code, monkeypatch):
    monkeypatch.setattr(verify, "_play", lambda *_: pytest.fail("unexpected playback"))
    doc = single()
    change(doc)
    with pytest.raises(ProgramError) as exc:
        verify.verify_document(doc)
    assert exc.value.code == code


def unreachable():
    payload = single("tw-c23")
    payload["profile"]["instances"][0]["overrides"] = {"alert": {"price": "200"}}
    return payload


def test_unreachable_signal_and_faulty_checkpoint_never_claim_success(monkeypatch):
    proof = verify.verify_document(unreachable())
    assert proof["verdict"] == "incomplete" and proof["case_count"] > 0
    assert proof["members"][0]["gaps"] and proof["baseline"]["resume_equal"]
    play = verify._play

    def corrupt(plan, data, *, checkpoint=False):
        state = play(plan, data, checkpoint=checkpoint)
        if checkpoint:
            state["cursor"] -= 1
        return state

    monkeypatch.setattr(verify, "_play", corrupt)
    failed = verify.verify_document(single())
    assert failed["verdict"] == "failed"
    assert failed["baseline"]["failed_checks"] == ["resume"]
    assert not failed["baseline"]["resume_equal"]


def test_cli_distinguishes_pass_gap_and_invalid_document(tmp_path, capsys):
    args = ["verify-batch", "--offline", "--input"]
    assert main(args + [str(EXAMPLE)]) == 0
    assert json.loads(capsys.readouterr().out)["case_count"] == 22
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(unreachable()), encoding="utf-8")
    assert main(args + [str(path)]) == 2
    assert json.loads(capsys.readouterr().out)["verdict"] == "incomplete"
    path.write_text(json.dumps({**single(), "approval": True}), encoding="utf-8")
    assert main(args + [str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "UNKNOWN_FIELD"


@pytest.fixture(scope="module")
def replay():
    profile = normalize_profile(example()["profile"])
    data = verify.superpy_sim.dataset(profile["source"])
    plan = verify._plan(profile, lambda name, _: draft(name), data)
    state = verify._play(plan, data)
    initial = opening_positions(plan, data)
    assert not audit(plan, data, state, initial)
    return plan, data, state, initial


@pytest.mark.parametrize(
    "corruption,expected",
    [
        ("owner", "ownership"),
        ("account", "report_scope"),
        ("duplicate", "execution_identity"),
        ("missing_ack", "ack"),
        ("extra_fill", "execution_identity"),
        ("cash", "cash"),
        ("position", "positions"),
        ("remaining", "balance"),
        ("capacity", "liquidity"),
        ("price", "fill_price"),
        ("time", "fill_time"),
        ("tag", "request"),
        ("wrong_tif", "ack"),
        ("bad_quantity", "execution_identity"),
        ("mutations", "runtime"),
        ("source", "completion"),
        ("unknown_report", "report_scope"),
    ],
)
def test_audit_detects_synthetic_ledger_corruption(replay, corruption, expected):
    plan, data, original, initial = replay
    state = deepcopy(original)
    ledger = state["ledger"]
    wire = ledger["superpy"]
    fill = next(r for r in wire["reports"] if r["kind"] == "ExecReport")
    oid = fill["id"]
    account = ledger["accounts"][ledger["orders"][oid]["instance"]]
    if corruption == "owner":
        wire["orders"][oid]["scope"]["Account"] = "different"
    elif corruption == "account":
        fill["row"]["Account"] = "different"
    elif corruption == "duplicate":
        wire["reports"].append(deepcopy(fill))
    elif corruption == "missing_ack":
        wire["reports"] = [
            r for r in wire["reports"] if not (r["id"] == oid and r["kind"] == "OrderReport")
        ]
    elif corruption == "extra_fill":
        ledger["audit"].append(deepcopy(next(r for r in ledger["audit"] if r["kind"] == "fill")))
    elif corruption == "cash":
        account["cash"] = "1"
    elif corruption == "position":
        account["positions"].append(
            dict(instance=ledger["orders"][oid]["instance"], symbol="DEMO-X", side="long", lots=1)
        )
    elif corruption == "remaining":
        ledger["orders"][oid]["remaining_lots"] += 1
    elif corruption == "tag":
        wire["orders"][oid]["request"]["name"] = "unrelated"
    elif corruption == "bad_quantity":
        fill["row"]["DealQtyN"] = "1"
    elif corruption == "wrong_tif":
        ack = next(
            row for row in wire["reports"] if row["id"] == oid and row["kind"] == "OrderReport"
        )
        ack["row"]["TimeInForceN"] = "UNKNOWN"
    elif corruption in ("price", "time"):
        # Corrupt both the ledger and matching report. Agreement between the two
        # is insufficient when the tape or time-in-force says otherwise.
        event = next(row for row in ledger["audit"] if row.get("effect_id") == fill["effect"])
        if corruption == "time":
            event["at"] = fill["row"]["ReportTimeN"] = "08:00"
        else:
            event["price"] = fill["row"]["PriceN"] = "101.5"
    elif corruption == "capacity":
        frames = deepcopy(data.frames)
        for frame in frames:
            for quote in frame.get("SWQuote", []):
                quote["volume"] = 0
        data = replace(data, frames=frames)
    elif corruption == "mutations":
        state["brokerMutations"] = 1
    elif corruption == "source":
        state["source_hash"] = "changed"
    else:
        fill["kind"] = "Status"
    assert expected in audit(plan, data, state, initial)
