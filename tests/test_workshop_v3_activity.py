from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_v3_activity import DRAFT_LEASE_SECONDS, RECENT_LIMIT
from steamer_card_engine.workshop_v3_store import EngineStore
from test_workshop_v3_api import app_for, client_for, invoke, operator


def test_author_progress_is_observable_before_publication_and_survives_restart(tmp_path, monkeypatch):
    app = app_for(tmp_path)
    with client_for(app) as client:
        reader = operator(client)
        author = {"Authorization": "Bearer " + (tmp_path / "v3/author.token").read_text().strip()}
        invoke(client, "POST", "/activity", 403, headers=reader, json={"title": "簽入"})
        work = invoke(client, "POST", "/activity", headers=author, json={"title": "條件單草稿"})["id"]
        base = "/activity/" + work
        graph = invoke(client, "GET", "/catalog", headers=reader)["decks"][0]["deck"] | {"version": 99}
        invoke(client, "POST", base + "/compile", headers=author, json=graph)
        assert invoke(client, "GET", "/activity", headers=reader)["jobs"][0]["detail"] == "compiled"
        invoke(client, "POST", base + "/pulse", headers=author, json={})
        svc = app.state.workshop_v3
        entered, release = Event(), Event()
        exercise = svc.exercise

        def observe_validation(g, **options):
            assert options["adapter"] is True
            entered.set()
            assert release.wait(10)
            return exercise(g, **options)

        monkeypatch.setattr(svc, "exercise", observe_validation)
        with ThreadPoolExecutor(max_workers=1) as worker:
            receipt = worker.submit(invoke, client, "POST", base + "/proposals", headers=author, json=graph)
            try:
                assert entered.wait(10)
                assert invoke(client, "GET", "/activity", headers=reader)["jobs"][0]["stage"] == "testing"
                invoke(client, "POST", base + "/close", 409, headers=author, json={"outcome": "cancelled"})
                assert svc.store.read_deck(graph["id"], 99) is None
            finally:
                release.set()
            assert receipt.result()["evidence"]["validated"] is True
            assert receipt.result()["evidence"]["broker"]["live"] is False
        job = invoke(client, "GET", "/activity", headers=reader)["jobs"][0]
        assert (job["stage"], job["deck_id"], job["version"]) == ("published", graph["id"], 99)
        assert job["trail"][-3:] == ["testing", "publishing", "published"]
        invoke(client, "POST", base + "/pulse", 409, headers=author, json={})
        invoke(client, "POST", "/activity", headers=author, json={"title": "另一項工作"})
    with client_for(app_for(tmp_path)) as client:
        jobs = invoke(client, "GET", "/activity", headers=operator(client))["jobs"]
        assert {j["stage"] for j in jobs} == {"published", "interrupted"}


def test_expiry_failure_and_terminal_history_are_bounded(tmp_path, monkeypatch):
    store = EngineStore(tmp_path / "journal.sqlite3")
    journal = store.activity
    clock = [10000]
    monkeypatch.setattr("steamer_card_engine.workshop_v3_activity.time", lambda: clock[0])
    keep = journal.begin("仍在製作")["id"]
    clock[0] += DRAFT_LEASE_SECONDS + 1
    assert journal.snapshot()["jobs"][0]["detail"] == "HEARTBEAT_EXPIRED"
    with pytest.raises(ProgramError, match="WORK_STATE_CONFLICT"):
        journal.change(keep, ("drafting",), "testing")
    active = journal.begin("保留進行中")["id"]
    for _ in range(RECENT_LIMIT + 3):
        done = journal.begin("小工作")["id"]
        journal.change(done, ("drafting",), "finished")
    jobs = journal.snapshot()["jobs"]
    assert len(jobs) <= RECENT_LIMIT + 1
    assert next(j for j in jobs if j["id"] == active)["stage"] == "drafting"


def test_legacy_proposal_failure_and_operator_actions_have_distinct_receipts(tmp_path):
    with client_for(app_for(tmp_path)) as client:
        reader = operator(client)
        author = {"Authorization": "Bearer " + (tmp_path / "v3/author.token").read_text().strip()}
        assert invoke(client, "GET", "/activity", headers=reader)["jobs"] == []
        invoke(client, "POST", "/proposals", 409, headers=author, json={"name": "待修正組合"})
        job = invoke(client, "GET", "/activity", headers=reader)["jobs"][0]
        assert job["stage"] == "failed" and job["detail"] and job["deck_id"] is None
        invoke(client, "POST", "/activity/" + job["id"] + "/proposals", 403, headers=reader, json={})
        assert len(invoke(client, "GET", "/activity", headers=reader)["jobs"]) == 1
