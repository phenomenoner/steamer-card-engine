import json
from copy import deepcopy

import pytest

from steamer_card_engine.card_program import identifier
from steamer_card_engine.workshop_plan import compile_graph, default_deck
from steamer_card_engine.workshop_v3_migration import preview_migration


def test_mixed_rows_validate_independently_and_keep_original_unchanged():
    one = default_deck("conditions")
    two = deepcopy(one)
    two["version"] = 2
    document = {"schema": "steamer-workshop-history/v2", "decks": {
        "conditions": [one, {"name": "broken"}, two], "unknown": [one]}}
    original = deepcopy(document)
    preview = preview_migration("web", document)
    assert [item["status"] for item in preview["rows"]] == ["valid", "invalid", "valid", "invalid"]
    assert [preview["rows"][i]["deck"]["version"] for i in (0, 2)] == [1, 2]
    assert preview["rows"][1]["path"] == "$.decks.conditions[1]"
    assert document == original
    for row in (preview["rows"][0], preview["rows"][2]):
        compile_graph(row["deck"])
        assert row["deck"]["id"] != "conditions"
        assert identifier(row["deck"]["id"], "id") == row["deck"]["id"]


def test_legacy_and_history_same_deck_identity_for_both_sources_and_retry():
    deck = default_deck("conditions")
    history = {"schema": "steamer-workshop-history/v2", "decks": {"conditions": [deck]}}
    web = preview_migration("web", json.dumps(history))
    desktop = preview_migration("desktop-webview", {"conditions": deck})
    assert web == preview_migration("web", json.dumps(history))
    assert web["rows"][0]["deck"]["id"] == desktop["rows"][0]["deck"]["id"]
    changed = deepcopy(deck)
    changed["name"] += " changed"
    assert preview_migration("web", {"conditions": changed})["rows"][0]["deck"]["id"] != web["rows"][0]["deck"]["id"]


def test_bad_document_versions_and_alias_boundaries():
    for document in ("{", [], {"schema": "other"}, {"schema": "steamer-workshop-history/v2", "decks": []}):
        assert preview_migration("web", document)["rows"][0]["status"] == "invalid"
    with pytest.raises(ValueError):
        preview_migration("elsewhere", {})
    one = default_deck("conditions")
    doc = {"schema": "steamer-workshop-history/v2", "decks": {"conditions": [one, one]}}
    assert preview_migration("web", doc)["rows"][1]["diagnostic"]["code"] == "VERSION_ORDER"
    for key in ("conditions", "bubble", "depth"):
        row = preview_migration("web", {key: default_deck(key)})["rows"][0]
        assert row["status"] == "valid"
        assert len(row["deck"]["id"]) <= 80
