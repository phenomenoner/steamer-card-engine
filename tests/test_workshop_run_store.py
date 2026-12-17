from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_run_store import WorkshopRunStore


@pytest.fixture
def sample():
    request = {"source": "synthetic", "decks": {"buy": {"version": "v1"}}}
    plans = {"buy": "abc123"}
    replay = {"replayId": "replay1", "source": {"id": "synthetic"}, "frames": [
        {"runs": [{"template": {"id": "buy"}, "planId": "abc123"}]},
        {"runs": [{"template": {"id": "buy"}, "planId": "abc123"}]},
    ]}
    return request, plans, replay


def test_persistence_and_idempotency(tmp_path, sample):
    request, plans, replay = sample
    database = tmp_path / "runs.db"
    store = WorkshopRunStore(database)
    activation = store.activate("request1", request, plans)
    assert activation["status"] == "waiting"
    assert WorkshopRunStore(database).read(activation["activationId"]) == activation
    assert store.activate("request1", deepcopy(request), plans) == activation
    result = store.complete(activation["activationId"], replay)
    assert result["status"] == "completed"
    assert result["replay"]["replayId"] == "replay1"
    assert [frame["seq"] for frame in result["replay"]["frames"]] == [1, 2]
    assert "seq" not in replay["frames"][0]
    assert WorkshopRunStore(database).read(activation["activationId"]) == result
    assert store.complete(activation["activationId"], replay) == result
    assert store.activate("request1", request, plans) == result


def test_conflicts_and_validation(tmp_path, sample):
    request, plans, replay = sample
    store = WorkshopRunStore(tmp_path / "runs.db")
    activation = store.activate("request1", request, plans)
    activation_id = activation["activationId"]
    with pytest.raises(ProgramError) as conflict:
        store.activate("request1", {**request, "source": "other"}, plans)
    assert conflict.value.code == "ACTIVATION_CONFLICT"
    wrong = deepcopy(replay)
    wrong["source"]["id"] = "other"
    with pytest.raises(ProgramError) as source:
        store.complete(activation_id, wrong)
    assert source.value.code == "SOURCE_MISMATCH"
    wrong = deepcopy(replay)
    wrong["frames"][-1]["runs"][0]["planId"] = "different"
    with pytest.raises(ProgramError) as plan:
        store.complete(activation_id, wrong)
    assert plan.value.code == "PLAN_MISMATCH"
    assert store.read(activation_id)["status"] == "waiting"
    store.complete(activation_id, replay)
    wrong = deepcopy(replay)
    wrong["replayId"] = "another"
    with pytest.raises(ProgramError) as conflict:
        store.complete(activation_id, wrong)
    assert conflict.value.code == "REPLAY_CONFLICT"
    with pytest.raises(ProgramError) as missing:
        store.read("unknown")
    assert missing.value.code == "UNKNOWN_ACTIVATION"
    with pytest.raises(ProgramError):
        store.complete("bad/id", replay)
    with pytest.raises(ProgramError):
        store.complete(activation_id, {**replay, "frames": [{}]})


def test_concurrent_retries_use_one_activation_and_replay(tmp_path, sample):
    request, plans, replay = sample
    database = tmp_path / "runs.db"
    store = WorkshopRunStore(database)
    with ThreadPoolExecutor(max_workers=6) as pool:
        activations = list(pool.map(lambda _: store.activate("request1", request, plans), range(12)))
    assert len({entry["activationId"] for entry in activations}) == 1
    activation_id = activations[0]["activationId"]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: store.complete(activation_id, replay), range(12)))
    assert all(result == results[0] for result in results)
    assert WorkshopRunStore(database).read(activation_id) == results[0]
