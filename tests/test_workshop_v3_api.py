import pytest
from fastapi.testclient import TestClient

from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.workshop_v3_plan import PROFILE_SCHEMA
from steamer_card_engine.workshop_plan import default_deck

PREFIX = "/api/offline/workshop/v3"
ORIGIN = "http://127.0.0.1:8000"


def profile():
    return {"schema": PROFILE_SCHEMA, "id": "paper-basket", "name": "紙上雙組", "source": "synthetic",
            "account_mode": "independent", "sharing": True,
            "instances": [{"id": name, "deck_id": "conditions", "deck_version": 1} for name in ("alpha", "beta")]}


def app_for(tmp_path):
    return create_app(workshop_database=tmp_path / "v2.sqlite3", workshop_v3_directory=tmp_path / "v3")


def client_for(app):
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50123))


def invoke(client, method, path, expected=200, **kwargs):
    response = client.request(method, PREFIX + path, **kwargs)
    assert response.status_code == expected, response.text
    return response.json()


def operator(client):
    token = invoke(client, "POST", "/session", json={}, headers={"Origin": ORIGIN})["token"]
    return {"Authorization": f"Bearer {token}"}


def launch(client, headers):
    payload = profile()
    saved = invoke(client, "PUT", f"/profiles/{payload['id']}", headers=headers,
                   json={"profile": payload, "expected_revision": None})
    binding = {"profile_id": payload["id"], "revision": saved["revision"]}
    preview = invoke(client, "POST", "/preflight", headers=headers, json=binding)
    assert preview["plan"]["share_candidates"] and not preview["carryover"]["required"]
    request = {**binding, "preview_id": preview["preview_id"], "request_id": "start-basket"}
    run = invoke(client, "POST", "/runs", headers=headers, json=request)
    assert invoke(client, "POST", "/runs", headers=headers, json=request)["id"] == run["id"]
    invoke(client, "POST", "/runs", 409, headers=headers, json={**request, "request_id": "parallel-start"})
    return run


def test_preflight_reports_other_active_profile_and_requires_fresh_check(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as client:
        headers = operator(client)
        first = launch(client, headers)
        other = dict(profile(), id="comparison")
        invoke(client, "PUT", "/profiles/comparison", headers=headers,
               json={"profile": other, "expected_revision": None})
        binding = {"profile_id": other["id"], "revision": 1}
        blocked = invoke(client, "POST", "/preflight", headers=headers, json=binding)
        assert blocked["occupied"] == {"id": first["id"], "status": "running", "name": profile()["name"]}
        assert not blocked["carryover"]["required"]
        invoke(client, "POST", f"/runs/{first['id']}/control", headers=headers,
               json={"action": "stop", "expected_revision": first["revision"], "request_id": "stop-first"})
        stale = invoke(client, "POST", "/runs", 409, headers=headers, json={
            **binding, "preview_id": blocked["preview_id"], "request_id": "old-request"})
        assert stale["diagnostic"]["code"] == "STALE_PREVIEW"
        ready = invoke(client, "POST", "/preflight", headers=headers, json=binding)
        assert ready["occupied"] is None
        assert ready["preview_id"] != blocked["preview_id"]


def test_v3_default_catalog_permissions_and_real_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as client:
        headers = operator(client)
        catalog = invoke(client, "GET", "/catalog", headers=headers)
        assert {item["deck"]["id"] for item in catalog["decks"]} == (
            {"conditions", "bubble", "depth", "entry-oco"} | {f"tw-c{i:02}" for i in range(1, 31)}
        )
        assert all(item["evidence"]["validated"] for item in catalog["decks"])
        invoke(client, "POST", "/session", 403, json={}, headers={"Origin": "http://untrusted.invalid"})
        author = (tmp_path / "v3" / "author.token").read_text(encoding="ascii").strip()
        author_headers = {"Authorization": "Bearer " + author}
        invoke(client, "POST", "/runs", 403, headers=author_headers, json={})
        invoke(client, "POST", "/compile", headers=author_headers, json=catalog["decks"][0]["deck"])
        run = launch(client, headers)
        change = {"action": "advance", "limit": 3, "expected_revision": run["revision"], "request_id": "first-ticks"}
        route = f"/runs/{run['id']}/control"
        advanced = invoke(client, "POST", route, headers=headers, json=change)
        assert advanced["state"]["cursor"] == 3
        assert advanced["state"]["share_receipts"]
        assert invoke(client, "POST", route, headers=headers, json=change) == advanced
        assert invoke(client, "POST", route, 409, headers=headers, json={**change, "request_id": "stale"})
    with client_for(app_for(tmp_path)) as client:
        headers = operator(client)
        resumed = invoke(client, "GET", f"/runs/{run['id']}", headers=headers)
        assert resumed["state"]["status"] == "needs_reconcile"
        assert resumed["state"]["cursor"] == 3
        assert resumed["revision"] > advanced["revision"]
        resumed = invoke(client, "POST", route, headers=headers, json={
            "action": "reconcile", "expected_revision": resumed["revision"], "request_id": "confirm-recovery"})
        assert resumed["state"]["status"] == "running"


def test_author_proposal_uses_engine_verification_and_remains_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as client:
        author = (tmp_path / "v3" / "author.token").read_text(encoding="ascii").strip()
        headers = {"Authorization": "Bearer " + author}
        catalog = invoke(client, "GET", "/catalog", headers=headers)
        deck = next(item["deck"] for item in catalog["decks"] if item["deck"]["id"] == "conditions")
        deck = {**deck, "id": "author-proposed", "name": "Agent 新組合"}
        made = invoke(client, "POST", "/proposals", json=deck, headers=headers)
        assert made["evidence"]["validated"] and made["evidence"]["mode"] == "isolated_fixture"
        assert invoke(client, "POST", "/proposals", json=deck, headers=headers) == made
        invoke(client, "POST", "/proposals", 409, json={**deck, "name": "mutated"}, headers=headers)


def test_archive_keeps_pinned_profiles_but_refuses_new_references(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as client:
        operator_headers = operator(client)
        saved = profile()
        invoke(client, "PUT", f"/profiles/{saved['id']}", headers=operator_headers,
               json={"profile": saved, "expected_revision": None})
        author = (tmp_path / "v3" / "author.token").read_text(encoding="ascii").strip()
        author_headers = {"Authorization": "Bearer " + author}
        archive = {"deck_id": "conditions", "deck_version": 1, "archived": True}
        invoke(client, "POST", "/proposals/archive", 403, headers=operator_headers, json=archive)
        result = invoke(client, "POST", "/proposals/archive", headers=author_headers, json=archive)
        assert result["status"] == "archived"
        catalog = invoke(client, "GET", "/catalog", headers=operator_headers)
        assert next(row for row in catalog["decks"] if row["deck"]["id"] == "conditions")["status"] == "archived"
        invoke(client, "POST", "/preflight", headers=operator_headers,
               json={"profile_id": saved["id"], "revision": 1})
        new = {**saved, "id": "new-profile"}
        invoke(client, "PUT", "/profiles/new-profile", 422, headers=operator_headers,
               json={"profile": new, "expected_revision": None})
        restored = invoke(client, "POST", "/proposals/archive", headers=author_headers, json={**archive, "archived": False})
        assert restored["status"] == "available"
        invoke(client, "PUT", "/profiles/new-profile", headers=operator_headers,
               json={"profile": new, "expected_revision": None})


def test_author_exercise_has_a_single_bounded_slot(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    app = app_for(tmp_path)
    with client_for(app) as client:
        token = (tmp_path / "v3" / "author.token").read_text(encoding="ascii").strip()
        headers = {"Authorization": f"Bearer {token}"}
        deck = invoke(client, "GET", "/catalog", headers=headers)["decks"][0]["deck"]
        with app.state.workshop_v3.exercise_slot:
            refused = invoke(client, "POST", "/dry-run", 409, headers=headers, json=deck)
            assert refused["diagnostic"]["code"] == "ACTIVE_EXERCISE"
        assert invoke(client, "POST", "/dry-run", headers=headers, json=deck)["validated"]


@pytest.mark.parametrize("host", ["wrong.invalid", "127.0.0.1:3333"])
def test_v3_admission_applies_to_service(tmp_path, monkeypatch, host):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as client:
        invoke(client, "POST", "/session", 403, json={}, headers={"Origin": ORIGIN, "Host": host})


def test_shared_batch_stop_preview_and_exact_carryover(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as client:
        headers = operator(client)
        document = profile() | {"account_mode": "shared"}
        document["instances"][0]["overrides"] = {"entry": {"lots": "3"}}
        binding = {"profile_id": document["id"], "revision": 1}
        path = f"/profiles/{document['id']}"
        invoke(client, "PUT", path, headers=headers, json={"profile": document, "expected_revision": None})
        preview = invoke(client, "POST", "/preflight", headers=headers, json=binding)
        def start(request_id, saved):
            return invoke(client, "POST", "/runs", headers=headers, json={
                **binding, "preview_id": saved["preview_id"], "request_id": request_id, "accept_carryover": True})

        run = start("first-shared", preview)
        route = f"/runs/{run['id']}"

        def command(current, action, request_id, expected=200, **fields):
            return invoke(client, "POST", route + "/control", expected, headers=headers, json={
                "action": action, "request_id": request_id, "expected_revision": current["revision"], **fields})

        def confirm(current, action, **fields):
            return invoke(client, "POST", route + "/control-preview", headers=headers, json={
                "action": action, "expected_revision": current["revision"], **fields})["confirmation"]

        run = command(run, "advance", "ticks", limit=6)
        order = next(order for order in run["state"]["ledger"]["orders"].values() if order["remaining_lots"])
        order_id = order["id"]
        transfer = {"instance": "beta", "symbol": "DEMO-A", "lots": 1}
        approval = confirm(run, "allocate_position", **transfer)
        moved = command(run, "allocate_position", "allocate-once", confirmation=approval, **transfer)
        assert command(run, "allocate_position", "allocate-once", confirmation=approval, **transfer) == moved
        assert any(row["instance"] == "beta" for row in moved["state"]["ledger"]["accounts"]["shared"]["positions"])
        stop = command(moved, "stop", "request-stop")
        assert stop["state"]["status"] == "needs_reconcile"
        second = invoke(client, "POST", "/preflight", headers=headers, json=binding)
        assert second["carryover"]["outstanding"]
        invoke(client, "POST", "/runs", 409, headers=headers, json={
            **binding, "preview_id": second["preview_id"], "request_id": "blocked-by-outstanding"})
        fields = {"order_id": order_id, "price": "102"}
        approval = confirm(stop, "amend_order", **fields)
        amended = command(stop, "amend_order", "amend-once", confirmation=approval, **fields)
        assert amended["state"]["ledger"]["orders"][order_id]["price"] == "102"
        command(amended, "cancel_order", "unconfirmed", 409, order_id=order_id)
        for candidate in amended["state"]["ledger"]["orders"].values():
            if candidate["remaining_lots"]:
                fields = {"order_id": candidate["id"]}
                approval = confirm(amended, "cancel_order", **fields)
                amended = command(amended, "cancel_order", "cancel-" + candidate["id"], confirmation=approval, **fields)
        final = command(amended, "reconcile", "confirm-stop")
        assert final["state"]["status"] == "stopped"
        assert final["state"]["ledger"]["accounts"]["shared"]["reserved_cash"] == "0"
        fresh = invoke(client, "POST", "/preflight", headers=headers, json=binding)
        assert fresh["carryover"]["required"]
        assert fresh["carryover_block"] is None
        invoke(client, "POST", "/runs", 409, headers=headers, json={
            **binding, "preview_id": second["preview_id"], "request_id": "stale-carryover", "accept_carryover": True})
        continued = start("second-shared", fresh)
        assert continued["state"]["ledger"]["accounts"] == final["state"]["ledger"]["accounts"]
        assert continued["state"]["brokerMutations"] == 0
        changed = dict(document, account_mode="independent", allocations=[])
        invoke(client, "PUT", path, headers=headers, json={"profile": changed, "expected_revision": 1})
        incompatible = invoke(client, "POST", "/preflight", headers=headers, json={**binding, "revision": 2})
        assert incompatible["carryover_block"]["code"] == "CARRYOVER_SCOPE_CHANGED"


def test_v3_import_both_origins_and_read_only_research(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as client:
        headers = operator(client)
        document = {"conditions": default_deck("conditions"), "broken": {}}
        for source in ("web", "desktop-webview"):
            body = {"source": source, "document": document}
            preview = invoke(client, "POST", "/import/preview", headers=headers, json=body)
            assert [row["status"] for row in preview["rows"]] == ["valid", "invalid"]
            result = invoke(client, "POST", "/import", headers=headers, json={**body, "preview_id": preview["preview_id"]})
            assert [row["status"] for row in result["rows"]] == ["imported", "invalid"]
        catalog = invoke(client, "GET", "/catalog", headers=headers)
        imported = [item["deck"] for item in catalog["decks"] if item["evidence"]["provenance"] == "legacy-import"]
        assert len(imported) == 1
        for model in ("ticks", "ohlc"):
            research = invoke(client, "POST", "/research", headers=headers,
                              json={"deck_id": imported[0]["id"], "deck_version": 1, "model": model})
            assert research["result"] and research["model"] == model
        smart = {"deck_id": "tw-c11", "deck_version": 1, "model": "ticks"}
        research = invoke(client, "POST", "/research", headers=headers, json=smart)
        assert research["result"]["result"]["fills"][0]["symbol"] == "DEMO-C"
        error = invoke(client, "POST", "/research", 409, headers=headers, json={**smart, "model": "ohlc"})
        assert error["diagnostic"]["code"] == "SMART_TICKS_REQUIRED"
        assert invoke(client, "GET", "/runs", headers=headers) == []


def test_host_clock_gap_fences_stale_control_before_effect(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    app = app_for(tmp_path)
    with client_for(app) as client:
        headers = operator(client)
        run = launch(client, headers)
        service = app.state.workshop_v3
        tick, wall = service.host_sample
        service.host_sample = tick - 60, wall - 60
        route = f"/runs/{run['id']}"
        invoke(client, "POST", route + "/control", 409, headers=headers,
               json={"action":"advance", "limit":10, "expected_revision":run["revision"], "request_id":"before-suspend"})
        recovered = invoke(client, "GET", route, headers=headers)
        assert recovered["revision"] == run["revision"] + 1
        assert recovered["state"]["recovery"] == {"reason":"host_clock_gap", "cursor":0}
        assert recovered["state"]["ledger"] == run["state"]["ledger"]
        assert recovered["state"]["status"] == "needs_reconcile"
        confirmed = invoke(client, "POST", route + "/control", headers=headers,
                           json={"action":"reconcile", "expected_revision":recovered["revision"], "request_id":"readback-confirm"})
        assert confirmed["state"]["status"] == "running"


def test_superpy_overrides_checked_before_start(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMER_V3_PORT", "8000")
    with client_for(app_for(tmp_path)) as c:
        headers = operator(c)
        payload = {**profile(), "source": "superpy-sim"}
        item = {"id": "alpha", "deck_id": "tw-c01", "deck_version": 1}
        payload["instances"] = [item]
        path = f"/profiles/{payload['id']}"
        preview = {"profile_id": payload["id"], "revision": 1}
        invoke(c, "PUT", path, headers=headers, json={"profile": payload, "expected_revision": None})
        plan = invoke(c, "POST", "/preflight", headers=headers, json=preview)["plan"]
        assert plan["broker"]["live"] is False
        item["overrides"] = {"entry": {"limit": "102.1"}}
        invoke(c, "PUT", path, headers=headers, json={"profile": payload, "expected_revision": 1})
        result = invoke(c, "POST", "/preflight", 422, headers=headers, json={**preview, "revision": 2})
        assert result["diagnostic"]["code"] == "SUPERPY_PRICE_STEP"
