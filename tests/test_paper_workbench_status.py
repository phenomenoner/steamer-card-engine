from __future__ import annotations

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import time_ns

from fastapi.testclient import TestClient
import pytest

from steamer_card_engine.card_program import compile_plan
from steamer_card_engine.dashboard import create_app
from steamer_card_engine.offline_replay import evaluate
from steamer_card_engine.paper_status import PaperStatusSource


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"
STATUS = "/api/offline/paper/status"


@pytest.fixture
def source(tmp_path):
    source = PaperStatusSource(
        database=tmp_path / "paper #1.sqlite", account="paper-a", plan=tmp_path / "plan.json",
        target=EXAMPLES / "tw-fixture-v1.json", scenario=tmp_path / "scenario.json",
    )
    artifact = compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")
    source.plan.write_text(json.dumps(artifact), encoding="utf-8")
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    scenario.pop("expected")
    target = json.loads(source.target.read_bytes())
    order_id = evaluate(artifact, target, scenario)["orders"][0]["order_id"]
    scenario["events"][3] = {
        "kind": "report", "id": "uncertain", "at": scenario["events"][3]["at"],
        "order_id": order_id, "status": "unknown",
    }
    source.scenario.write_text(json.dumps(scenario), encoding="utf-8")
    return source


def run_cli(source, stop_after):
    result = subprocess.run([
        sys.executable, "-I", "-m", "steamer_card_engine", "replay", "evaluate",
        "--journal", str(source.database), "--account", source.account, "--plan", str(source.plan),
        "--target", str(source.target), "--scenario", str(source.scenario),
        "--stop-after", str(stop_after), "--json",
    ], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def assert_cli_status(response, cli, state):
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    actual = response.json()
    for key in ("journal_account", "journal_generation", "journal_events", "mode", "origin",
                "plan_id", "scenario_id", "positions", "cash", "orders", "broker_mutations"):
        assert actual[key] == cli[key]
    assert actual["orders"][0]["state"] == state
    assert actual["orders"][0]["remaining_shares"] == 2000
    assert actual["writer_lease"] == "released"
    assert actual["origin"] == "synthetic" and actual["mode"] == "offline_paper"
    assert actual["broker_mutations"] == 0
    return actual


def test_cli_commits_across_restart_and_isolated_read_only_workbench(source):
    working = run_cli(source, 3)
    peer = replace(source, account="paper-b")
    assert run_cli(peer, 3)["orders"][0]["state"] == "working"
    with TestClient(create_app(paper_source=source)) as client:
        before = source.database.read_bytes()
        first = assert_cli_status(client.get(STATUS), working, "working")
        assert first["journal_account"] == source.account and first["journal_generation"] == 1
        assert source.database.read_bytes() == before
        unknown = run_cli(source, 5)
        before = source.database.read_bytes()
        latest = assert_cli_status(client.get(STATUS), unknown, "unknown")
        assert latest["journal_generation"] == 2 and latest["journal_events"] == 5
    with TestClient(create_app(paper_source=source)) as reopened:
        ignored_path = source.database.with_name("unconfigured.sqlite")
        assert reopened.get(STATUS, params={
            "account": peer.account, "journal": str(ignored_path),
        }).json() == latest
        assert reopened.post(STATUS).status_code == 405
        assert not ignored_path.exists()
    with TestClient(create_app(paper_source=peer)) as other:
        actual = other.get(STATUS).json()
        assert actual["orders"][0]["state"] == "working"
        assert actual["journal_generation"] == 1 and actual["journal_account"] == peer.account
    assert source.database.read_bytes() == before


def test_missing_unconfigured_and_invalid_sources_have_no_ledger(source):
    assert TestClient(create_app()).get(STATUS).status_code == 503
    client = TestClient(create_app(paper_source=source))
    assert client.get(STATUS).status_code == 503
    assert not source.database.exists()
    damaged = source.database.with_name("invalid.sqlite")
    damaged.write_bytes(b"not a SQLite journal")
    invalid = TestClient(create_app(paper_source=replace(source, database=damaged))).get(STATUS)
    assert invalid.status_code == 503 and invalid.json() == {"detail": "PAPER_SOURCE_UNAVAILABLE"}
    assert damaged.read_bytes() == b"not a SQLite journal"
    run_cli(source, 3)
    missing = TestClient(create_app(paper_source=replace(source, account="absent"))).get(STATUS)
    assert missing.status_code == 404 and missing.json() == {"detail": "PAPER_ACCOUNT_MISSING"}
    scenario = json.loads(source.scenario.read_bytes())
    scenario["cash"] = "1"
    source.scenario.write_text(json.dumps(scenario), encoding="utf-8")
    response = client.get(STATUS)
    assert response.status_code == 503 and response.json() == {"detail": "PAPER_IDENTITY_MISMATCH"}
    scenario.update(origin="recorded_real", source_hash="a" * 64)
    source.scenario.write_text(json.dumps(scenario), encoding="utf-8")
    response = client.get(STATUS)
    assert response.status_code == 503 and response.json() == {"detail": "PAPER_SOURCE_MISMATCH"}


def test_event_cursor_reconnects_after_new_commits_without_repeating_rows(source):
    run_cli(source, 3)
    route = "/api/offline/paper/events"
    with TestClient(create_app(paper_source=source)) as client:
        response = client.get(route, params={"limit": 2})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        first = response.json()
        assert first["has_more"] and first["next_after"] == 2
        assert [row["sequence"] for row in first["events"]] == [1, 2]
        assert client.get(route, params={"after": 2}).status_code == 409
        assert client.get(route, params={"limit": 201}).status_code == 422
    run_cli(source, 5)
    peer = replace(source, account="paper-b")
    run_cli(peer, 5)
    raw = source.database.read_bytes()
    arguments = {"after": first["next_after"], "cursor": first["cursor"]}
    with TestClient(create_app(paper_source=source)) as reopened:
        response = reopened.get(route, params=arguments)
        assert response.status_code == 200
        resumed = response.json()
        assert not resumed["has_more"] and resumed["journal_generation"] == 2
        assert resumed["next_after"] == 5
        assert [row["sequence"] for row in resumed["events"]] == [3, 4, 5]
        assert resumed["events"][1]["effects"][0]["status"] == "unknown"
        wrong_scope = reopened.get(route, params={**arguments, "after": 20})
        assert wrong_scope.status_code == 409
        assert wrong_scope.json()["detail"] == "PAPER_CURSOR_AHEAD"
    with TestClient(create_app(paper_source=peer)) as other:
        stale = other.get(route, params=arguments)
        assert stale.status_code == 409 and stale.json()["detail"] == "PAPER_CURSOR_MISMATCH"
    assert source.database.read_bytes() == raw


def test_damaged_history_has_no_ledger(source):
    run_cli(source, 3)
    with closing(sqlite3.connect(source.database)) as db, db:
        db.execute("UPDATE paper_event_v1 SET effects='[]' WHERE seq=2")
    before = source.database.read_bytes()
    response = TestClient(create_app(paper_source=source)).get(STATUS)
    assert response.status_code == 503 and response.json() == {"detail": "PAPER_JOURNAL_MISMATCH"}
    assert source.database.read_bytes() == before


@pytest.mark.parametrize("lease,expected", [(60_000, "active"), (-60_000, "expired")])
def test_observing_writer_never_renews_releases_or_takes_over(source, lease, expected):
    run_cli(source, 3)
    with closing(sqlite3.connect(source.database)) as db, db:
        db.execute("UPDATE paper_account_v1 SET lease_until=?", (time_ns() // 1_000_000 + lease,))
    before = source.database.read_bytes()
    response = TestClient(create_app(paper_source=source)).get(STATUS)
    assert response.status_code == 200 and response.json()["writer_lease"] == expected
    assert response.json()["journal_generation"] == 1
    assert source.database.read_bytes() == before
