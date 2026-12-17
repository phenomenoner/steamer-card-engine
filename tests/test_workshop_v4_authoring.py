from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
from time import monotonic

import pytest
from fastapi.testclient import TestClient

from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.workshop_v3_cli import backup
from steamer_card_engine.workshop_v4_contract import SUGGESTION
from steamer_card_engine.workshop_v4_recovery import export_delta
from steamer_card_engine.workshop_v4_store import APPROVAL_SECONDS


BASE = "http://127.0.0.1:8000"
V3 = "/api/offline/workshop/v3"
V4 = "/api/offline/workshop/v4"
ROOT = Path(__file__).resolve().parents[1]


def app(directory, enable=True):
    return create_app(workshop_database=directory / "legacy.sqlite3", workshop_v3_directory=directory,
                      workshop_v4_enabled=enable)


def client(application):
    return TestClient(application, base_url=BASE, client=("127.0.0.1", 49001))


def call(c, method, path, headers=None, document=None, expected=200):
    response = c.request(method, path, headers=headers, json=document)
    assert response.status_code == expected, response.text
    return response.json()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def operator(c):
    return auth(call(c, "POST", V3 + "/session", {"Origin": BASE}, {})["token"])


def connection(c, op, workspace, label="測試作者"):
    result = call(c, "POST", V4 + "/connections", op, {"workspace_id": workspace, "label": label})
    return result["id"], auth(result["credential"])


def approval(c, op, workspace, request, effect="approve", expected=200):
    keys = ("request_id", "author_id", "digest")
    return call(c, "POST", V4 + f"/operator/{effect}", op,
                {"workspace_id": workspace, **{key: request[key] for key in keys}}, expected)


def submit(c, author, workspace, key, action, document, **kwargs):
    return call(c, "POST", V4 + "/requests", author,
                {"workspace_id": workspace, "request_id": key, "action": action, "document": document, **kwargs})


def publish(c, author, workspace, key, expected=200):
    return call(c, "POST", V4 + "/publish", author, {"workspace_id": workspace, "request_id": key}, expected)


@pytest.fixture
def draft():
    import json

    return json.loads((ROOT / "examples/offline/workshop-v4-volume.json").read_text(encoding="utf-8"))


def test_discovery_reuse_publication_and_operator_suggestion(tmp_path, draft):
    with client(app(tmp_path)) as c:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/describe", op)["workspace_id"]
        _, author = connection(c, op, workspace)
        descriptor = call(c, "GET", V4 + "/describe", author)
        assert descriptor["scope"] == "author" and descriptor["fields"]["deck"]["presentation"]["cover_input"] is False
        card = call(c, "GET", V4 + "/lookup/card/volume", author)
        assert {field["key"]: field["unit"] for field in card["fields"]} == {"price": "元", "quantity": "張", "lots": "張"}
        assert card["behavior"]["price_comparison"] == "gte" and card["behavior"]["orders_per_node"] == 1
        matched = call(c, "GET", V4 + "/catalog?kind=card&q=volume", author)
        assert "volume" in {item["id"] for item in matched["cards"]}

        preset = {"schema": "steamer-workshop-card/v1", "id": "valid-volume", "version": 1,
                  "title": "價量樣板", "base": "volume", "values": {"price": "102", "quantity": "3", "lots": "1"}}
        request = submit(c, author, workspace, "preset-1", "preset", preset)
        assert publish(c, author, workspace, "preset-1", 409)["code"] == "APPROVAL_REQUIRED"
        approval(c, op, workspace, request)
        assert publish(c, author, workspace, "preset-1")["target"]["id"] == preset["id"]
        entry = next(node for node in draft["cards"] if node["id"] == "entry")
        entry["preset_ref"] = {"id": preset["id"], "version": 1}
        entry["values"] = {"quantity": "3"}
        compiled = call(c, "POST", V4 + "/compile", author, draft)
        assert compiled["plan"]["cards"][1]["values"]["price"] == "102"
        simulated = call(c, "POST", V4 + "/dry-run", author, draft)
        assert simulated["result"]["orders"] > 0 and simulated["result"]["filled_lots"] > 0
        assert simulated["result"]["triggered_nodes"] == ["entry"]
        assert sum(row["lots"] for row in simulated["result"]["fills"]) == simulated["result"]["filled_lots"]
        assert simulated["result"]["notification_nodes"] == ["record"]
        no_trigger = deepcopy(draft)
        no_trigger["cards"][1]["values"]["price"] = "105"
        assert call(c, "POST", V4 + "/dry-run", author, no_trigger)["result"]["orders"] == 0
        request = submit(c, author, workspace, "deck-1", "deck", draft, evidence_id=simulated["evidence_id"])
        approval(c, op, workspace, request)
        receipt = publish(c, author, workspace, "deck-1")
        assert publish(c, author, workspace, "deck-1") == receipt
        row = call(c, "GET", V4 + f"/lookup/deck/{draft['id']}?version=1", author)
        assert row["deck"]["cards"][1]["preset"]["id"] == preset["id"]
        assert row["evidence"]["authoring"]["preset_refs"]["entry"]["id"] == preset["id"]

        profile = {"schema": "steamer-workshop-profile/v3", "id": "sandbox", "name": "紙上驗收", "source": "synthetic",
                   "account_mode": "independent", "sharing": True, "instances": []}
        document = {"schema": SUGGESTION, "instances": [{"id": "position", "deck_id": draft["id"], "deck_version": 1}]}
        payload = {"document": document, "profile": profile, "expected_revision": None}
        assert call(c, "POST", V4 + "/suggestions/preview", author, payload, 403)["code"] == "CAPABILITY_DENIED"
        after = call(c, "POST", V4 + "/suggestions/preview", op, payload)
        assert after["profile"]["instances"][0]["deck_id"] == draft["id"]
        assert call(c, "GET", V3 + "/profiles", op) == []
        assert call(c, "GET", V3 + "/runs", op) == []
        call(c, "PUT", V3 + "/profiles/sandbox", op, {"profile": after["profile"], "expected_revision": None})
        assert call(c, "POST", V4 + "/suggestions/preview", op, payload, 409)["code"] == "STALE_PROFILE"

        request = submit(c, author, workspace, "archive-preset-1", "archive-preset", {"id": preset["id"], "version": 1})
        approval(c, op, workspace, request)
        publish(c, author, workspace, "archive-preset-1")
        assert call(c, "POST", V4 + "/compile", author, draft, 422)["code"] == "PRESET_UNAVAILABLE"
        assert call(c, "GET", V4 + f"/lookup/deck/{draft['id']}?version=1", author)["deck"] == row["deck"]
        assert call(c, "POST", V3 + "/preflight", op, {"profile_id": "sandbox", "revision": 1})["plan"]


def test_smart_example_can_be_reused_with_its_own_exercise_receipt(tmp_path):
    with client(app(tmp_path)) as c:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/describe", op)["workspace_id"]
        _, author = connection(c, op, workspace)
        catalog = call(c, "GET", V4 + "/catalog?kind=deck&q=TW-C", author)
        assert len(catalog["decks"]) == 30
        row = call(c, "GET", V4 + "/lookup/deck/tw-c15?version=1", author)
        draft = {**row["deck"], "id": "my-first-fill"}
        draft["cards"][1]["values"]["limit"] = "104"
        proof = call(c, "POST", V4 + "/dry-run", author, draft)
        assert proof["result"]["orders"] == 1 and proof["result"]["filled_lots"] == 2
        request = submit(c, author, workspace, "first-fill", "deck", draft, evidence_id=proof["evidence_id"])
        approval(c, op, workspace, request)
        assert publish(c, author, workspace, "first-fill")["target"]["id"] == draft["id"]


def test_authority_recovery_expiry_and_same_version_race(tmp_path, draft):
    application = app(tmp_path)
    with client(application) as c:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/operator", op)["workspace_id"]
        first_id, first = connection(c, op, workspace)
        _, second = connection(c, op, workspace, "另一個作者")
        now = 1000
        application.state.workshop_v4.store.clock = lambda: now
        initial = submit(c, first, workspace, "first", "deck", draft)
        assert call(c, "GET", V4 + "/requests/first", second, expected=404)["code"] == "UNKNOWN_REQUEST"
        assert approval(c, op, workspace, {**initial, "digest": "changed"}, expected=409)["code"] == "REQUEST_CONFLICT"
        approval(c, op, workspace, initial)
        now += APPROVAL_SECONDS
        assert publish(c, first, workspace, "first", 409)["code"] == "APPROVAL_REQUIRED"
        approval(c, op, workspace, initial)
        assert publish(c, first, "other-workspace", "first", 409)["code"] == "WORKSPACE_CONFLICT"
        approval(c, op, workspace, initial, effect="revoke")
        assert publish(c, first, workspace, "first", 409)["code"] == "APPROVAL_REQUIRED"

        a = submit(c, first, workspace, "race-a", "deck", draft)
        b = submit(c, second, workspace, "race-b", "deck", {**draft, "name": "相異版本"})
        approval(c, op, workspace, a)
        approval(c, op, workspace, b)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda pair: c.post(V4 + "/publish", headers=pair[0],
                                json={"workspace_id": workspace, "request_id": pair[1]}),
                                      [(first, "race-a"), (second, "race-b")]))
        assert sorted(response.status_code for response in responses) == [200, 409]
        i = next(i for i, response in enumerate(responses) if response.status_code == 200)
        winner, key = (first, "race-a") if i == 0 else (second, "race-b")
        receipt = responses[i].json()
        assert call(c, "GET", V4 + f"/requests/{key}", winner)["receipt"] == receipt
        assert publish(c, winner, workspace, key) == receipt
        call(c, "POST", V4 + "/connections/revoke", op, {"workspace_id": workspace, "author_id": first_id})
        assert publish(c, first, workspace, "race-a", 401)["code"] == "CREDENTIAL_DENIED"
        pending = submit(c, second, workspace, "pending", "deck", {**draft, "id": "another-deck"})
        approval(c, op, workspace, pending)

    with client(app(tmp_path)) as c:
        assert call(c, "GET", V4 + "/requests/pending", second)["status"] == "interrupted"
        assert publish(c, second, workspace, "pending", 409)["code"] == "APPROVAL_REQUIRED"


def test_legacy_snapshot_and_authored_changes_leave_run_state_alone(tmp_path, draft):
    before, after = tmp_path / "before", tmp_path / "upgraded"
    with client(app(before, enable=False)) as c:
        op = operator(c)
        initial = call(c, "GET", V3 + "/catalog", op)
        assert c.get(V4 + "/health").status_code == 404
        v3_token = auth((before / "author.token").read_text().strip())
        legacy = call(c, "POST", V3 + "/proposals", v3_token, {**draft, "id": "legacy-sample"})
        assert legacy["evidence"]["validated"]
        after.mkdir()
        backup(before / "workshop-v3.sqlite3", after / "workshop-v3.sqlite3")
    with client(app(after)) as c:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/operator", op)["workspace_id"]
        legacy_header = auth((after / "author.token").read_text().strip())
        assert call(c, "POST", V3 + "/compile", legacy_header, draft)["plan"]
        assert call(c, "POST", V3 + "/proposals", legacy_header, draft, 422)["diagnostic"]["code"] == "UPGRADE_AUTHOR_CLI"
        assert call(c, "GET", V4 + "/describe", legacy_header, expected=401)["code"] == "CREDENTIAL_DENIED"
        assert {row["deck"]["id"] for row in initial["decks"]} < {row["deck"]["id"] for row in call(c, "GET", V3 + "/catalog", op)["decks"]}
        profile = {"schema": "steamer-workshop-profile/v3", "id": "run-41", "name": "運行隔離", "source": "synthetic",
                   "account_mode": "independent", "sharing": True,
                   "instances": [{"id": "base", "deck_id": "legacy-sample", "deck_version": 1}]}
        call(c, "PUT", V3 + "/profiles/run-41", op, {"profile": profile, "expected_revision": None})
        binding = {"profile_id": "run-41", "revision": 1}
        preview = call(c, "POST", V3 + "/preflight", op, binding)
        run = call(c, "POST", V3 + "/runs", op, {**binding, "preview_id": preview["preview_id"], "request_id": "paper-41"})
        _, author = connection(c, op, workspace)
        assert call(c, "GET", V3 + "/profiles", author, expected=401)["code"] == "credential_denied"
        pending = submit(c, author, workspace, "during-run", "deck", draft)
        approval(c, op, workspace, pending)
        publish(c, author, workspace, "during-run")
        read_back = call(c, "GET", V3 + f"/runs/{run['id']}", op)
        assert read_back["revision"] == run["revision"] and read_back["state"]["ledger"] == run["state"]["ledger"]
        assert read_back["plan"] == run["plan"]
    old_snapshot, upgraded_snapshot = tmp_path / "pre-v4.sqlite3", tmp_path / "post-v4.sqlite3"
    backup(before / "workshop-v3.sqlite3", old_snapshot)
    backup(after / "workshop-v3.sqlite3", upgraded_snapshot)
    delta = tmp_path / "recovery-delta.json"
    changes = export_delta(old_snapshot, upgraded_snapshot, delta)
    assert changes["counts"]["v3_decks"] == 1 and changes["counts"]["v3_runs"] == 1
    assert "v4_authors" not in delta.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        export_delta(old_snapshot, upgraded_snapshot, delta)


def test_approval_and_busy_effects_are_local_to_the_correct_workspace(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    with client(app(first)) as c, client(app(second)) as other:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/operator", op)["workspace_id"]
        _, author = connection(c, op, workspace)
        distinct = call(other, "GET", V4 + "/operator", operator(other))["workspace_id"]
        assert distinct != workspace
        assert call(other, "GET", V4 + "/describe", author, expected=401)["code"] == "CREDENTIAL_DENIED"
        preset = {"schema": "steamer-workshop-card/v1", "id": "busy-test", "version": 1,
                  "title": "忙碌驗證", "base": "liquidity", "values": {"count": "2", "min": "50"}}
        with closing(sqlite3.connect(first / "workshop-v3.sqlite3")) as locked:
            locked.execute("BEGIN IMMEDIATE")
            start = monotonic()
            error = call(c, "POST", V4 + "/requests", author,
                         {"workspace_id": workspace, "request_id": "busy-request", "action": "preset",
                          "document": preset}, expected=409)
            assert error["code"] == "WORKSPACE_BUSY" and monotonic() - start < 3
            assert call(c, "GET", V4 + "/catalog?kind=preset", author)["presets"] == []
            locked.rollback()
        request = submit(c, author, workspace, "busy-request", "preset", preset)
        approval(c, op, workspace, request)
        assert publish(c, author, workspace, "busy-request")["status"] == "available"


def test_capability_guard_covers_lookup_requests_and_publication(tmp_path, monkeypatch):
    from dataclasses import replace
    from steamer_card_engine import superpy_sim

    with client(app(tmp_path)) as c:
        op = operator(c)
        descriptor = call(c, "GET", V4 + "/describe", op)
        workspace = descriptor["workspace_id"]
        _, author = connection(c, op, workspace)
        assert descriptor["broker"]["live"] is False
        assert not call(c, "GET", V4 + "/lookup/card/short", author)["superpy"]["supported"]
        depth = call(c, "GET", V4 + "/lookup/deck/depth?version=1", author)
        assert not depth["broker"]["supported"]
        forbidden = {**depth["deck"], "id": "custom-short"}
        for route in ("/compile", "/dry-run"):
            assert call(c, "POST", V4 + route, author, forbidden, 422)["code"] == "SUPERPY_UNSUPPORTED_CARD"
        invalid = {"schema": "steamer-workshop-card/v1", "id": "invalid-limit", "version": 1,
                   "title": "限價樣板", "base": "limitBuy", "values": {"limit": "102.1", "lots": "1"}}
        for action, document, code in (("deck", forbidden, "SUPERPY_UNSUPPORTED_CARD"),
                                       ("preset", invalid, "SUPERPY_PRICE_STEP")):
            request = dict(workspace_id=workspace, request_id="invalid-"+action, action=action, document=document)
            assert call(c, "POST", V4 + "/requests", author, request, 422)["code"] == code

        row = call(c, "GET", V4 + "/lookup/deck/tw-c12?version=1", author)
        assert row["broker"]["supported"]
        draft = {**row["deck"], "id": "new-pair"}
        proof = call(c, "POST", V4 + "/dry-run", author, draft)
        assert proof["broker"]["submitted"] and proof["broker"]["exec_reports"]
        assert proof["broker"]["revision"] == descriptor["broker"]["revision"]
        request = submit(c, author, workspace, "valid-pair", "deck", draft, evidence_id=proof["evidence_id"])
        approval(c, op, workspace, request)
        original = superpy_sim.dataset
        monkeypatch.setattr(superpy_sim, "dataset", lambda s: replace(original(s), source_hash="different"))
        assert publish(c, author, workspace, "valid-pair", 409)["code"] == "EVIDENCE_CONFLICT"



def test_verify_author_and_operator_use_same_engine_without_publish(tmp_path):
    with client(app(tmp_path)) as c:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/describe", op)["workspace_id"]
        _, author = connection(c, op, workspace)
        draft = call(c, "GET", V4 + "/lookup/deck/entry-oco?version=1", author)["deck"]
        pinned = {"id": draft["id"], "version": draft["version"]}
        before = call(c, "POST", V4 + "/dry-run", author, draft)
        result = call(c, "POST", V4 + "/verify", author, draft)
        assert result["verdict"] == "passed" and "evidence_id" not in result
        assert result["baseline"]["source_hash"] == before["source_hash"]
        assert result["execution_fingerprint"] == before["execution_fingerprint"]
        assert call(c, "POST", V3 + "/verify", op, pinned) == result
        for key in ("conditions", "tw-c15", "tw-c22", "tw-c24", "tw-c28", "tw-c30"):
            graph = call(c, "GET", V4 + "/lookup/deck/" + key + "?version=1", author)["deck"]
            generated = call(c, "POST", V4 + "/verify", author, graph)
            assert generated["verdict"] == "passed" and generated["cases"]
            assert generated["generator"]["schema"] == "steamer-card-scenarios/v2"
            assert call(c, "POST", V3 + "/verify", op, {"id": key, "version": 1}) == generated
        call(c, "POST", V4 + "/verify", op, draft, 403)
        assert call(c, "POST", V3 + "/verify", op, draft, 404)["diagnostic"]["code"] == "UNKNOWN_FIELD"
        call(c, "POST", V3 + "/verify", op, {**pinned, "version": 2}, 404)
        assert not call(c, "GET", V4 + "/operator", op)["requests"]


def test_batch_verification_uses_the_pinned_preview_and_never_starts_a_run(tmp_path):
    import json
    from steamer_card_engine.workshop_batch_verify import verify_document

    payload = json.loads((ROOT / "examples/offline/workshop-v4-verify-batch.json").read_text(encoding="utf-8"))
    profile = payload["profile"]
    app_instance = app(tmp_path)
    with client(app_instance) as c:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/describe", op)["workspace_id"]
        _, author = connection(c, op, workspace)
        describe = call(c, "GET", V4 + "/describe", author)
        assert "verify-batch" in describe["permissions"]
        assert describe["data"]["verify-batch"]["schema"] == payload["schema"]
        call(c, "PUT", V3 + "/profiles/" + profile["id"], op, {"profile": profile, "expected_revision": None})
        binding = {"profile_id": profile["id"], "revision": 1}
        preview = call(c, "POST", V3 + "/preflight", op, binding)
        request = {**binding, "preview_id": preview["preview_id"]}
        operator_path, author_path = V3 + "/verify-batch", V4 + "/verify-batch"
        call(c, "POST", operator_path, author, request, 401)
        call(c, "POST", author_path, op, payload, 403)
        call(c, "POST", operator_path, op, {**request, "decks": []}, 404)
        stale = call(c, "POST", operator_path, op, {**request, "preview_id": "expired"}, 409)
        assert stale["diagnostic"]["code"] == "STALE_PREVIEW"
        with app_instance.state.workshop_v3.verification_slot():
            busy = call(c, "POST", operator_path, op, request, 409)
            assert busy["diagnostic"]["code"] == "ACTIVE_EXERCISE"
            assert call(c, "POST", author_path, author, payload, 409)["code"] == "ACTIVE_EXERCISE"
        author_proof = call(c, "POST", author_path, author, payload)
        assert author_proof == json.loads(json.dumps(verify_document(payload)))
        operator_proof = call(c, "POST", operator_path, op, request)
        assert operator_proof == {**author_proof, "preview_id": preview["preview_id"], "revision": 1}
        assert operator_proof["batch_plan_id"] == preview["plan"]["batch_plan_id"]
        profile["instances"][0]["overrides"]["entry"]["lots"] = "3"
        call(c, "PUT", V3 + "/profiles/" + profile["id"], op, {"profile": profile, "expected_revision": 1})
        stale = call(c, "POST", operator_path, op, request, 409)
        assert stale["diagnostic"]["code"] == "STALE_PROFILE"
        assert not call(c, "GET", V3 + "/runs", op)
        assert not call(c, "GET", V4 + "/operator", op)["requests"]


def test_author_verify_batch_resolves_private_draft_without_shadowing_the_catalog(tmp_path):
    with client(app(tmp_path)) as c:
        op = operator(c)
        workspace = call(c, "GET", V4 + "/describe", op)["workspace_id"]
        _, author = connection(c, op, workspace)
        deck = call(c, "GET", V4 + "/lookup/deck/tw-c13?version=1", author)["deck"]
        member = {"id": "child", "deck_id": deck["id"], "deck_version": 1}
        profile = {"schema": "steamer-workshop-profile/v3", "id": "check", "name": "未發佈",
                   "source": "superpy-sim", "account_mode": "independent", "sharing": True, "instances": [member]}
        payload = {"schema": "steamer-verify-batch/v1", "profile": profile, "decks": [deck]}
        path = V4 + "/verify-batch"
        assert call(c, "POST", path, author, payload, 409)["code"] == "DECK_CONFLICT"
        member["deck_id"] = deck["id"] = "private-branch"
        proof = call(c, "POST", path, author, payload)
        assert proof["verdict"] == "passed" and proof["members"][0]["deck_id"] == "private-branch"
        call(c, "GET", V4 + "/lookup/deck/private-branch?version=1", author, expected=404)
        assert not call(c, "GET", V3 + "/profiles", op)
        assert not call(c, "GET", V3 + "/runs", op)
