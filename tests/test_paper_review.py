import json
from pathlib import Path
import subprocess
import sys

from steamer_card_engine.card_program import compile_plan
from steamer_card_engine.offline_replay import evaluate
from steamer_card_engine.paper_review import review_snapshot
from steamer_card_engine.paper_snapshot import snapshot
from steamer_card_engine.paper_status import PaperStatusSource, read_paper_status
from steamer_card_engine.paper_store import evaluate_journaled


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def cli(*args):
    return subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine.paper_review", *args],
                          capture_output=True, text=True, check=False)


def prepare(directory):
    source = PaperStatusSource(directory / "paper.sqlite", "paper-tw", directory / "plan.json",
                               EXAMPLES / "tw-fixture-v1.json", directory / "scenario.json")
    plan = compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")
    source.plan.write_text(json.dumps(plan), encoding="utf-8")
    target = json.loads(source.target.read_bytes())
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    scenario.pop("expected")
    order_id = evaluate(plan, target, scenario)["orders"][0]["order_id"]
    scenario["events"].append({
        "id": "needs-reconciliation", "kind": "report", "at": "2026-12-08T09:00:05+08:00",
        "order_id": order_id, "status": "unknown",
    })
    source.scenario.write_text(json.dumps(scenario), encoding="utf-8")
    return source, plan, target, scenario


def evidence_args(source):
    return ["--account", source.account, "--journal", str(source.database), "--plan",
            str(source.plan), "--target", str(source.target), "--scenario", str(source.scenario)]


def test_review_cli_verified_journal_timeline_across_generations(tmp_path):
    source, plan, target, scenario = prepare(tmp_path)
    outcomes = []
    for name, limit in (("partial", 5), ("unknown", None)):
        evaluate_journaled(plan, target, scenario, source.database, source.account, stop_after=limit)
        document = snapshot(read_paper_status(source))
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(document), encoding="utf-8")
        before = (path.read_bytes(), source.database.read_bytes())
        output = cli("--snapshot", str(path), *evidence_args(source))
        assert output.returncode == 0, output.stderr or output.stdout
        result = json.loads(output.stdout)
        outcomes.append(result)
        assert result["snapshot_hash"] == document["snapshot_hash"]
        assert result["journal_account"] == source.account and result["origin"] == "synthetic"
        assert result["positions"] == {"DEMO_A": 1000} and result["cash"] == "103000"
        assert result["broker_mutations"] == 0 and result["timeline_source"] == "verified_supplied_journal"
        assert "snapshot_has_no_event_fingerprint" in result["source_gaps"]
        order = result["orders"][0]
        assert order["submitted_shares"] == 2000
        assert order["filled_shares"] == order["remaining_shares"] == 1000
        assert [event["kind"] for event in result["timeline"]][:3] == [
            "intent", "paper_order", "paper_fill",
        ]
        assert result["timeline"][0]["card_id"] == order["card_id"]
        assert result["timeline"][2]["order_id"] == order["order_id"]
        assert result["timeline"][2]["price"] == "103" and result["timeline"][2]["event_id"] == "q3"
        assert (path.read_bytes(), source.database.read_bytes()) == before
    first, second = outcomes
    assert (first["journal_generation"], second["journal_generation"]) == (1, 2)
    assert (first["orders"][0]["state"], first["orders"][0]["reconciliation"]) == (
        "partially_filled", "matched_to_paper_journal",
    )
    assert second["orders"][0]["state"] == "unknown" and second["orders"][0]["reconciliation"] == "pending"
    assert second["timeline"][-1]["status"] == "unknown"
    stale = cli("--snapshot", str(tmp_path / "partial.json"), *evidence_args(source))
    assert stale.returncode == 3
    assert json.loads(stale.stdout)["diagnostics"][0]["code"] == "PAPER_REVIEW_EVIDENCE_MISMATCH"


def test_review_summary_has_no_invented_history_and_rejects_unverified_sources(tmp_path):
    source, plan, target, scenario = prepare(tmp_path)
    evaluate_journaled(plan, target, scenario, source.database, source.account)
    document = snapshot(read_paper_status(source))
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    before = (source.database.read_bytes(), path.read_bytes())
    response = cli("--snapshot", str(path))
    assert response.returncode == 0, response.stderr
    result = json.loads(response.stdout)
    assert result["timeline"] is result["timeline_source"] is None
    assert "snapshot_has_no_execution_events" in result["source_gaps"]
    order = result["orders"][0]
    assert order["reconciliation"] == "pending" and order["remaining_shares"] == 1000
    assert order["filled_shares"] is order["submitted_shares"] is None
    assert (source.database.read_bytes(), path.read_bytes()) == before

    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(json.dumps(document["status"]), encoding="utf-8")
    legacy = cli("--snapshot", str(legacy_path))
    assert legacy.returncode == 3
    assert json.loads(legacy.stdout)["diagnostics"][0]["code"] == "VERSIONED_SNAPSHOT_REQUIRED"
    document["status"]["cash"] = "1"
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(document), encoding="utf-8")
    tampered = cli("--snapshot", str(tampered_path))
    assert tampered.returncode == 3
    assert json.loads(tampered.stdout)["diagnostics"][0]["code"] == "SNAPSHOT_HASH_MISMATCH"
    assert cli("--snapshot", str(path), "--journal", str(source.database)).returncode == 2


def test_matching_summary_cannot_fingerprint_an_independent_journal(tmp_path):
    directory = tmp_path / "alternate"
    directory.mkdir()
    original, plan, target, scenario = prepare(tmp_path)
    evaluate_journaled(plan, target, scenario, original.database, original.account)
    document = snapshot(read_paper_status(original))
    alternate, plan, target, scenario = prepare(directory)
    scenario["events"][4]["at"] = "2026-12-08T09:00:03.5+08:00"
    alternate.scenario.write_text(json.dumps(scenario), encoding="utf-8")
    evaluate_journaled(plan, target, scenario, alternate.database, alternate.account)
    assert snapshot(read_paper_status(alternate)) == document
    first, second = (review_snapshot(document, source) for source in (original, alternate))
    assert first["timeline"][2]["at"] != second["timeline"][2]["at"]
    assert first["source_gaps"] == second["source_gaps"] == ["snapshot_has_no_event_fingerprint"]
