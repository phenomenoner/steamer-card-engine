import os
import sqlite3
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_v3_cli import backup
from steamer_card_engine.workshop_v3_store import EngineStore, ServiceLock


def test_decks_and_profiles(tmp_path):
    store = EngineStore(tmp_path / 'v3.db')
    deck = {'id': 'd', 'version': 1}
    assert store.publish(deck, {'ok': True}) == {'deck': deck, 'evidence': {'ok': True}}
    assert store.publish(deck, {'ok': True})['deck'] == deck
    with pytest.raises(ProgramError):
        store.publish(deck, {'ok': False})
    assert store.read_deck('d', 1) == deck
    assert store.read_deck('none', 1) is None
    assert len(store.list_decks()) == 1
    assert store.put_profile({'id': 'p'}, None)['revision'] == 1
    with pytest.raises(ProgramError):
        store.put_profile({'id': 'p', 'x': 2}, 0)
    assert store.put_profile({'id': 'p', 'x': 2}, 1)['revision'] == 2
    assert store.get_profile('p')['revision'] == 2
    assert store.get_profile('missing') is None
    assert len(store.list_profiles()) == 1


def test_retries_revision_slot_restart_and_atomicity(tmp_path):
    store = EngineStore(tmp_path / 'v3.db')
    store.put_profile({'id': 'p'}, None)
    binding = {'profile_id': 'p', 'revision': 1, 'preview_id': 'a', 'accept_carryover': False}
    run = store.start('start', binding, {'plan': 1}, {'status': 'running', 'n': 0}, 1)
    assert store.get_started('start') == {'binding': binding, 'run': run}
    assert store.get_started('missing') is None
    with pytest.raises(ProgramError):
        store.start('other', binding, {}, {'status': 'running'}, 1)
    calls = []
    def advance(r):
        calls.append(1)
        return {**r['state'], 'n': r['state']['n'] + 1}
    changed = store.change(run['id'], 'step', 1, {'op': 'step'}, advance)
    assert store.change(run['id'], 'step', 1, {'op': 'step'}, advance) == changed
    assert calls == [1]
    with pytest.raises(ProgramError):
        store.change(run['id'], 'step', 1, {'op': 'different'}, advance)
    with pytest.raises(ProgramError):
        store.change(run['id'], 'stale', 1, {}, advance)
    def fail(r):
        r['state']['n'] = 100
        raise ValueError('fail')
    with pytest.raises(ValueError):
        store.change(run['id'], 'fail', 2, {}, fail)
    assert store.get_run(run['id']) == changed
    assert store.mark_interrupted() == 1
    assert store.mark_interrupted() == 0
    recovered = store.get_run(run['id'])
    assert recovered['revision'] == 3 and recovered['state']['status'] == 'needs_reconcile'
    store.change(run['id'], 'finish', 3, {}, lambda r: {**r['state'], 'status': 'completed'})
    store.put_profile({'id': 'p', 'changed': True}, 1)
    assert store.start('start', binding, {}, {'status': 'running'}, 1)['id'] == run['id']
    with pytest.raises(ProgramError):
        store.start('start', {**binding, 'preview_id': 'b'}, {}, {'status': 'running'}, 1)
    with pytest.raises(ProgramError):
        store.start('new', binding, {}, {'status': 'running'}, 1)
    new = store.start('new', binding, {}, {'status': 'running'}, 2)
    assert store.list_runs()[0]['id'] == new['id']
    with pytest.raises(ProgramError):
        store.change(run['id'], 'revive', 4, {}, lambda r: {'status': 'running'})


def test_process_lock(tmp_path):
    code = "from pathlib import Path; from steamer_card_engine.workshop_v3_store import ServiceLock; import sys;\nwith ServiceLock(Path(sys.argv[1])): print('acquired')"
    env = dict(os.environ)
    with ServiceLock(tmp_path):
        proc = subprocess.run([sys.executable, '-c', code, str(tmp_path)], capture_output=True, text=True, env=env)
        assert proc.returncode != 0
        assert 'SERVICE_LOCKED' in proc.stderr
    proc = subprocess.run([sys.executable, '-c', code, str(tmp_path)], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    assert 'acquired' in proc.stdout
    assert (tmp_path / '.workshop-v3.lock').exists()


def test_backup_can_restore_into_new_location_without_overwriting_existing_copy(tmp_path):
    origin = EngineStore(tmp_path / "source.sqlite3")
    destination = tmp_path / "restored.sqlite3"
    origin.put_profile({"id": "p", "source": "synthetic"}, None)
    assert backup(origin.path, destination)["status"] == "ok"
    origin.put_profile({"id": "p", "source": "calendar-closed"}, 1)
    with pytest.raises(FileExistsError):
        backup(origin.path, destination)
    restored = EngineStore(destination)
    assert restored.get_profile("p") == {"profile": {"id": "p", "source": "synthetic"}, "revision": 1}


def test_sqlite_quota_failure_leaves_run_and_request_retryable(tmp_path, monkeypatch):
    store = EngineStore(tmp_path / "engine.sqlite3")
    store.put_profile({"id": "p"}, None)
    binding = {"profile_id": "p", "revision": 1, "preview_id": "a", "accept_carryover": False}
    run = store.start("start", binding, {}, {"status": "running", "cursor": 0}, 1)
    normal_connect = store._connect

    def quota_connect():
        connection = normal_connect()
        pages = connection.execute("PRAGMA page_count").fetchone()[0]
        connection.execute(f"PRAGMA max_page_count = {pages}")
        return connection

    with monkeypatch.context() as context:
        context.setattr(store, "_connect", quota_connect)
        with pytest.raises(sqlite3.Error) as failure:
            store.change(run["id"], "step", 1, {"action": "advance"},
                         lambda value: {**value["state"], "cursor": 1, "evidence": "x" * 512_000})
        assert failure.value.sqlite_errorcode == sqlite3.SQLITE_FULL
    assert store.get_run(run["id"]) == run
    retried = store.change(run["id"], "step", 1, {"action": "advance"},
                           lambda value: {**value["state"], "cursor": 1})
    assert retried["revision"] == 2 and retried["state"]["cursor"] == 1
