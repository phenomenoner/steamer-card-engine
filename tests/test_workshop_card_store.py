from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_card_store import WorkshopCardStore, preview_card
from steamer_card_engine.workshop_plan import CARDS, PORTS, SERVICES


def document(base="shortPool"):
    return {"schema": "steamer-workshop-card/v1", "id": "my-card", "version": 1,
            "title": " My card ", "base": base,
            "values": {item["key"]: item["value"] for item in CARDS[base]["fields"]}}


def test_preview_uses_builtin_contract_including_fieldless_cards():
    for base in CARDS:
        result = preview_card(document(base))
        assert result["title"] == "My card"
        assert result["inputs"] == PORTS[base][0]
        assert result["outputs"] == {**PORTS[base][1], "receipt": "StageReceipt"}
        assert result["services"] == list(SERVICES[base])
        assert len(result["fingerprint"]) == 64
    assert any(not CARDS[base]["fields"] for base in CARDS)


@pytest.mark.parametrize(("mutate", "path"), [
    (lambda d: d.update(schema="other"), "card.schema"),
    (lambda d: d.update(id="bad id"), "card.id"),
    (lambda d: d.update(version=True), "card.version"),
    (lambda d: d.update(title=" "), "card.title"),
    (lambda d: d.update(base="unknown"), "card.base"),
    (lambda d: d.update(scope={}), "card.scope"),
    (lambda d: d.update(values={}), "card.values.count"),
    (lambda d: d["values"].update(min="not a number"), "card.values.min"),
    (lambda d: d["values"].update(extra="1"), "card.values.extra"),
])
def test_invalid_input_reports_path(mutate, path):
    card = document()
    mutate(card)
    with pytest.raises(ProgramError) as error:
        preview_card(card)
    assert error.value.path == path


def test_immutable_versions_normalized_readback_and_order(tmp_path):
    store = WorkshopCardStore(tmp_path / "state.sqlite")
    first = document()
    result = store.save(first)
    equivalent = deepcopy(first)
    equivalent["values"]["min"] = result["values"]["min"] + ".0"
    assert preview_card(equivalent) == result
    assert store.save(equivalent) == result
    second = deepcopy(first)
    second.update(version=2, title="New")
    assert store.save(second) == preview_card(second)
    assert store.read("my-card", 1) == result
    assert store.list() == [result, preview_card(second)]
    first["title"] = "Changed"
    with pytest.raises(ProgramError) as error:
        store.save(first)
    assert error.value.code == "CARD_VERSION_CONFLICT"
    assert store.read("my-card", 1) == result
    with pytest.raises(ProgramError) as error:
        store.read("my-card", 3)
    assert error.value.code == "UNKNOWN_CARD"


def test_concurrent_same_version_is_idempotent(tmp_path):
    store = WorkshopCardStore(tmp_path / "state.sqlite")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(store.save, [document() for _ in range(8)]))
    assert all(result == results[0] for result in results)
    assert store.list() == [results[0]]
