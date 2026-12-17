from fastapi.testclient import TestClient

from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.workshop_operations import preview_operation
from steamer_card_engine.workshop_replay import default_deck


BASE = "/api/offline/workshop/activations"


def prepare(tmp_path):
    database = tmp_path / "workshop.sqlite3"
    client = TestClient(create_app(workshop_database=database))
    condition = default_deck("conditions")
    condition["stages"][1]["values"]["lots"] = "10"
    outcome = client.post(BASE, json={"requestId": "working-1", "source": "synthetic",
                                     "decks": {"conditions": condition, "bubble": default_deck("bubble")}}).json()
    return client, BASE + "/" + outcome["activationId"], database


def preview_and_confirm(client, url, request):
    preview = client.post(url + "/operations/preview", json=request)
    assert preview.status_code == 200, preview.text
    payload = {"previewId": preview.json()["previewId"], "operation": request}
    result = client.post(url + "/operations/confirm", json=payload)
    assert result.status_code == 200, result.text
    return payload, result.json()


def test_paper_operations_are_bound_recoverable_and_do_not_mutate_the_replay(tmp_path):
    client, url, database = prepare(tmp_path)
    receipt = client.post(url + "/replay", json={}).json()
    initial = client.get(url + "/ledgers/conditions").json()
    order = initial["orders"][0]
    assert order["remaining_shares"] > 0
    request = {"requestId": "change-1", "action": "replace", "blueprint": "conditions",
               "orderId": order["order_id"], "limit": "102"}
    payload, changed = preview_and_confirm(client, url, request)
    assert changed["controls"][-1]["order"] == {"limit_price": "102"}
    assert changed["controls"][-1]["brokerMutations"] == 0
    assert client.post(url + "/operations/confirm", json=payload).json() == changed
    cancel = {**request, "requestId": "cancel-1", "action": "cancel"}
    del cancel["limit"]
    _, result = preview_and_confirm(client, url, cancel)
    restarted = TestClient(create_app(workshop_database=database))
    assert restarted.get(url).json() == result
    assert result["replay"] == receipt["replay"]
    ledger = restarted.get(url + "/ledgers/conditions").json()
    assert ledger["positions"] == initial["positions"]
    assert int(float(ledger["reserved_cash"])) == 0
    assert ledger["orders"][0]["state"] == "canceled"
    unknown = receipt
    unknown["replay"]["frames"][-1]["runs"][0]["ledger"]["orders"][0]["state"] = "unknown"
    preview = preview_operation(unknown, cancel)
    assert preview["state"] == "reconcile" and "order" not in preview


def test_pause_blocks_new_entry_and_keeps_bubble_guard(tmp_path):
    client, url, _ = prepare(tmp_path)
    pause = {"requestId": "pause-1", "action": "pause"}
    payload, outcome = preview_and_confirm(client, url, pause)
    assert outcome["controls"][-1]["action"] == "pause"
    resume = {"requestId": "resume-1", "action": "resume"}
    preview = client.post(url + "/operations/preview", json=resume).json()
    result = client.post(url + "/replay", json={}).json()
    condition, bubble = result["replay"]["frames"][-1]["runs"]
    assert condition["steps"][1]["label"] == "暫停新進場"
    assert any("部分出場" in row["title"] for row in bubble["receipts"])
    assert client.post(url + "/operations/confirm", json={"previewId": preview["previewId"], "operation": resume}).status_code == 422
    assert client.post(url + "/operations/confirm", json=payload).json() == result
