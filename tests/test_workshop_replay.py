from copy import deepcopy
from dataclasses import replace
import json

from fastapi.testclient import TestClient

from steamer_card_engine.dashboard.api import create_app
from steamer_card_engine.workshop_api import replay_request
from steamer_card_engine.workshop_replay import default_deck, replay
from steamer_card_engine.workshop_sources import synthetic


def launch(source="synthetic", **decks):
    return replay_request({"source": source, "decks": decks})


def test_engine_walks_three_saved_blueprints_with_reproducible_receipts():
    decks = {key: default_deck(key) for key in ("conditions", "bubble", "depth")}
    result = launch(**decks)
    assert result["brokerMutations"] == 0
    assert launch(**decks)["replayId"] == result["replayId"]
    ticks = result["frames"]
    assert ticks[0]["runs"][2]["steps"][1]["label"] == "等待上游"
    assert any("已確認 1／3" in tick["runs"][2]["steps"][1]["detail"] for tick in ticks)
    condition, bubble, depth = ticks[-1]["runs"]
    assert "紙上買進 1 張" in condition["receipts"][-1]["detail"]
    assert any("部分出場" in receipt["title"] for receipt in bubble["receipts"])
    assert "回補 1 張" in depth["receipts"][-1]["detail"]
    assert condition["lastOutcome"] == bubble["lastOutcome"] == depth["lastOutcome"] == "done"
    assert depth["remainingLots"] == bubble["remainingLots"] == 0

    changed = deepcopy(decks)
    changed["depth"]["stages"][2]["values"]["budget"] = "10000"
    result = launch(**changed)
    depth = result["frames"][-1]["runs"][2]
    assert depth["steps"][2]["label"] == "額度不足"
    assert depth["steps"][3]["state"] == depth["steps"][4]["state"] == "skipped"
    assert depth["remainingLots"] == 0


def test_engine_route_validates_before_using_capture_paths(monkeypatch):
    monkeypatch.delenv("STEAMER_WORKSHOP_BUBBLE_CAPTURE", raising=False)
    client = TestClient(create_app())
    sources = client.get("/api/offline/workshop/sources").json()
    assert sources[0]["available"] and not sources[1]["available"]
    payload = {"source": "bubble-demo", "decks": {"bubble": default_deck("bubble")}}
    response = client.post("/api/offline/workshop/replay", json=payload)
    assert response.status_code == 422
    assert response.json()["diagnostic"]["code"] == "SOURCE_UNAVAILABLE"
    payload["decks"]["bubble"]["stages"][1]["values"]["stop"] = "-1"
    response = client.post("/api/offline/workshop/replay", json=payload)
    assert response.status_code == 422
    assert response.json()["diagnostic"]["code"] == "INVALID_PARAMETER"
    payload["source"] = "synthetic"
    payload["decks"]["bubble"]["stages"][1] = {"card": "timed", "values": {"minute": "23"}}
    response = client.post("/api/offline/workshop/replay", json=payload)
    assert response.status_code == 200
    result = response.json()
    assert result["frames"][-1]["at"] == "13:23"
    assert result["frames"][-1]["runs"][0]["remainingLots"] == 0


def write_tape(path, rows):
    data = [
        {"topic": name, "session": "sample", "seq": index, "received_at": at, "payload": payload}
        for index, (name, at, payload) in enumerate(rows, 1)
    ]
    path.write_text("\n".join(json.dumps(row) for row in data), encoding="utf-8")


def test_recorded_trial_books_cannot_trigger_score_and_receipt_replaces_identity(tmp_path, monkeypatch):
    path = tmp_path / "demo.jsonl"
    day = "2026-12-07"
    stamp = day + "T08:49:00+08:00"
    write_tape(path, [
        ("session_start", stamp, {"quote_source": "live_raw"}),
        ("strategy_setup", stamp, {"universe": ["private"], "metadata": {"private": {
            "day": day, "reference": "100", "turnover": [10, 20], "sell_first": True, "restricted": False,
        }}}),
        ("sdk_raw_quote", stamp, {"generation": 1, "raw": {
            "symbol": "private", "data_type": 1, "simtrade": 1, "status_remarks": 128,
        }}),
    ])
    monkeypatch.setenv("STEAMER_WORKSHOP_DEPTH_SETUP", str(path))
    result = launch("depth-trial", depth=default_deck("depth"))
    assert result["source"]["counts"]["試撮／狀態不明已排除"] == 1
    assert result["frames"][-1]["runs"][0]["steps"][1]["label"] == "本次未觸發"
    assert "private" not in json.dumps(result)
    assert result["brokerMutations"] == 0


def test_bubble_uses_only_recorded_trades_and_synthetic_starting_position(tmp_path, monkeypatch):
    path = tmp_path / "bubble.jsonl"
    stamp = "2026-12-07T09:01:00+08:00"
    start = ("session_start", stamp, {"quote_source": "live_raw"})
    quotes = [("accepted_trade", stamp, {"symbol": "private", "at": stamp, "last": price, "trade_shares": 3000})
              for price in (100, 103)]
    write_tape(path, [start, *quotes])
    monkeypatch.setenv("STEAMER_WORKSHOP_BUBBLE_CAPTURE", str(path))
    result = launch("bubble-demo", bubble=default_deck("bubble"))
    run = result["frames"][-1]["runs"][0]
    assert "停利 · 出場 2 張 @ 103" in run["receipts"][-1]["detail"]
    assert "private" not in json.dumps(result)
    assert result["source"]["origin"] == "recorded_input"


def test_condition_waits_for_later_liquidity_and_reports_ledger():
    decks = {"conditions": default_deck("conditions")}
    dataset = synthetic({})
    only_trigger = replace(dataset, frames=tuple(
        frame for frame in dataset.frames if frame["at"] <= "09:04" or frame["kind"] == "close"
    ))
    working = replay(only_trigger, decks)["frames"][-1]["runs"][0]
    assert working["steps"][1]["label"] == "委託在途"
    assert working["ledger"]["outcome"] == "working"
    assert float(working["ledger"]["reserved_cash"]) == 103000
    assert not working["ledger"]["positions"]
    assert [item["kind"] for item in working["ledger"]["audit"]] == ["intent", "paper_order"]

    finished = replay(dataset, decks)["frames"][-1]["runs"][0]
    audit = finished["ledger"]["audit"]
    assert [item["kind"] for item in audit] == ["intent", "paper_order", "paper_fill"]
    assert len({item["order_id"] for item in audit}) == 1
    assert audit[2]["at"] > audit[0]["at"]
    assert finished["ledger"]["positions"] == {"DEMO-A": 1000}
    assert float(finished["ledger"]["reserved_cash"]) == 0


def test_normal_api_persists_validated_replay_and_reads_it_after_restart(tmp_path):
    database = tmp_path / "workshop.sqlite3"
    client = TestClient(create_app(workshop_database=database))
    base = "/api/offline/workshop/activations"
    assert client.post(base, content="{}").status_code == 415
    assert not database.exists()
    request = {"requestId": "condition-sim-1", "source": "synthetic",
               "decks": {"conditions": default_deck("conditions")}}
    waiting = client.post(base, json=request).json()
    assert waiting["status"] == "waiting"
    assert waiting["request"]["sourceHash"]
    key = waiting["activationId"]
    assert client.post(base, json=request).json() == waiting
    assert client.get(f"{base}/{key}").json() == waiting
    complete = client.post(f"{base}/{key}/replay", json={}).json()
    assert complete["status"] == "completed"
    assert complete["replay"]["brokerMutations"] == 0
    assert len(complete["replay"]["frames"]) == complete["replay"]["frames"][-1]["seq"]
    assert complete["replay"]["frames"][-1]["runs"][0]["ledger"]["positions"] == {"DEMO-A": 1000}
    restart = TestClient(create_app(workshop_database=database))
    assert restart.get(f"{base}/{key}").json() == complete
    assert restart.post(f"{base}/{key}/replay", json={}).json() == complete
    assert restart.get(f"{base}/missing").status_code == 404


def test_catalog_version_is_pinned_and_pool_can_fan_out(tmp_path):
    client = TestClient(create_app(workshop_database=tmp_path / "workshop.sqlite3"))
    base = "/api/offline/workshop/"
    first = {"schema": "steamer-workshop-card/v1", "id": "tw-local-signal", "version": 1,
             "title": "本地觸價", "base": "touch", "values": {"price": "102", "lots": "1"}}
    invalid = {**first, "values": {"price": "0", "lots": "1"}}
    response = client.post(base + "cards/preview", json=invalid)
    assert response.json()["diagnostic"]["path"] == "card.values.price"
    version = client.post(base + "cards", json=first).json()
    second = {**first, "version": 2, "values": {"price": "103", "lots": "1"}}
    assert client.post(base + "cards", json=second).status_code == 200
    assert [card["version"] for card in client.get(base + "cards").json()] == [1, 2]

    deck = default_deck("conditions")
    deck["notifyFrom"] = "pool"
    deck["stages"][1]["preset"] = first
    deck["stages"][2] = {"card": "journal", "values": {}}
    result = client.post(base + "compile", json={"blueprint": "conditions", "deck": deck}).json()
    assert any(card.get("preset", {}).get("fingerprint") == version["fingerprint"]
               for card in result["plan"]["cards"])
    assert sum(wire["from"]["card"] == "pool" for wire in result["plan"]["connections"]) == 2
    receipt = client.post(base + "replay", json={"source": "synthetic", "decks": {"conditions": deck}}).json()
    pool = next(frame["runs"][0] for frame in receipt["frames"] if frame["at"] == "08:45")
    assert pool["planId"] == result["plan_id"]
    assert pool["steps"][2]["state"] == "done"
    assert pool["steps"][1]["state"] == "waiting"
    assert receipt["frames"][-1]["runs"][0]["ledger"]["positions"] == {"DEMO-A": 1000}


def test_stock_pool_expiry_and_paper_cash_have_distinct_results():
    decks = {"conditions": default_deck("conditions")}
    dataset = synthetic({})
    expensive = replace(dataset, opening_cash="102999")
    bad = replay(expensive, decks)["frames"][-1]["runs"][0]
    assert bad["steps"][1]["label"] == "資金不足"
    assert bad["ledger"]["audit"][-1]["kind"] == "risk_denied"
    fixed = replace(dataset, frames=(dataset.frames[0],
                                   {"at": "13:30", "kind": "trade", "label": "延後的時間"}))
    expired = replay(fixed, decks)["frames"][-1]["runs"][0]
    assert expired["steps"][1]["label"] == "股池無法使用"
    assert "已過期" in expired["steps"][1]["detail"]


def test_quote_staleness_and_shared_market_quota_are_visible_in_workshop():
    dataset = synthetic({})
    blocked = replace(dataset, frames=tuple(
        {**item, "at": {"09:01": "11:00", "09:02": "11:01", "09:03": "11:02",
                        "09:04": "11:03", "09:06": "11:04", "09:07": "11:05"}.get(item["at"], item["at"])}
        for item in dataset.frames))
    depth = default_deck("depth")
    result = replay(blocked, {"depth": depth})["frames"]
    assert any("行情已過期" in item["runs"][0]["steps"][1]["detail"] for item in result)
    assert result[-1]["runs"][0]["steps"][1]["label"] == "本次未觸發"
    limited = replay(replace(dataset, subscription_limit=1), {"conditions": default_deck("conditions"), "depth": depth})
    condition, depth = limited["frames"][1]["runs"]
    assert condition["marketResources"]["DEMO-A"] == "subscribed"
    assert depth["marketResources"]["DEMO-A"] == "shared"
    assert list(depth["marketResources"].values()).count("subscription_limit") >= 1


def test_bubble_origin_keeps_opening_inventory_out_of_intraday_scope():
    deck = default_deck("bubble")
    deck["stages"][0] = {"card": "intraday", "values": {}}
    dataset = synthetic({})
    frames = tuple({**frame, "positions": [{**row, "round": "任意的顯示標籤"} for row in frame["positions"]]}
                   if "positions" in frame else frame for frame in dataset.frames)
    result = replay(replace(dataset, frames=frames), {"bubble": deck})
    assert "DEMO-A 2 張" in result["frames"][2]["runs"][0]["steps"][0]["detail"]
    assert "DEMO-B" not in result["frames"][2]["runs"][0]["steps"][0]["detail"]


def test_clock_changes_plan_and_receipt_but_not_synthetic_tape_identity():
    deck = default_deck("bubble")
    deck["stages"][1] = {"card": "timed", "values": {"minute": "21"}}
    first = launch(bubble=deepcopy(deck))
    deck["stages"][1]["values"]["minute"] = "24"
    second = launch(bubble=deck)
    assert first["source"]["sourceHash"] == second["source"]["sourceHash"]
    assert first["replayId"] != second["replayId"]
    assert any(frame["at"] == "13:21" and frame["event"].startswith("排程") for frame in first["frames"])
    assert first["frames"][-1]["at"] == "13:23"
    assert second["frames"][-1]["at"] == "13:27"


def test_research_entry_binds_shared_plan_for_two_models_and_rejects_incompatible_sources():
    client = TestClient(create_app())
    base = "/api/offline/workshop/"
    deck = default_deck("conditions")
    branch = {"blueprint": "conditions", "deck": deck}
    compiled = client.post(base + "compile", json=branch).json()
    request = {**branch, "source": "synthetic"}
    tick = client.post(base + "research", json={**request, "model": "ticks"}).json()
    bars = client.post(base + "research", json={**request, "model": "ohlc"}).json()
    assert (tick["plan_id"], bars["plan_id"]) == (compiled["plan_id"], compiled["plan_id"])
    assert tick["input_fingerprint"] != bars["input_fingerprint"]
    wrong = client.post(base + "research", json={**request, "model": "ohlc", "source": "bubble-demo"})
    assert wrong.status_code == 422
    assert wrong.json()["diagnostic"]["code"] == "INCOMPATIBLE_DATA"


def test_workshop_desktop_origin_uses_the_same_local_api_without_global_cors():
    client = TestClient(create_app())
    origin = "http://tauri.localhost"
    headers = {"Origin": origin, "Access-Control-Request-Method": "POST",
               "Access-Control-Request-Headers": "content-type"}
    preflight = client.options("/api/offline/workshop/activations", headers=headers)
    assert preflight.headers["access-control-allow-origin"] == origin
    assert client.options("/api/offline/workshop/activations", headers={**headers, "Origin": "https://example.com"}).status_code == 400
    assert "access-control-allow-origin" not in client.get("/api/health", headers={"Origin": origin}).headers


def test_two_distinct_trades_at_the_same_timestamp_keep_distinct_paper_orders():
    dataset = synthetic({})
    opening = dataset.frames[1]
    trade = {"at": "09:04", "kind": "trade", "label": "同時間兩筆成交",
             "quotes": {"DEMO-A": {"price": 103, "lots": 1}}}
    close = {"at": "13:30", "kind": "close", "label": "收盤"}
    outcome = replay(replace(dataset, frames=(opening, trade, trade, close)),
                     {"bubble": default_deck("bubble")})["frames"][-1]["runs"][0]
    orders = [item for item in outcome["ledger"]["orders"] if item["symbol"] == "DEMO-A"]
    assert len({order["order_id"] for order in orders}) == 2
    assert outcome["ledger"]["positions"] == {"DEMO-B": 1000}
