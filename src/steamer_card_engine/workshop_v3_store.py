"""Transactional persistence and process ownership for the V3 workshop engine.

The service must hold ServiceLock for its entire lifetime before opening EngineStore.
Callbacks passed to change must be pure: external effects cannot be rolled back by SQLite.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from .card_program import ProgramError, identifier, integer
from .workshop_v3_activity import ActivityJournal

_ACTIVE = ('running', 'paused', 'needs_reconcile')
_STATUSES = (*_ACTIVE, 'completed', 'stopped')


def _json(value, path):
    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProgramError('INVALID_JSON', path, 'Expected JSON-compatible data') from exc


def _object(value, path):
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise ProgramError('EXPECTED_TABLE', path, 'Expected an object')
    return value


def _state(value):
    _object(value, 'state')
    if value.get('status') not in _STATUSES:
        raise ProgramError('INVALID_STATUS', 'state.status', 'Invalid run status')
    return _json(value, 'state')


class ServiceLock:
    """Nonblocking OS lock; the persistent lock file must never be replaced."""
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._file = None

    def __enter__(self):
        if self._file is not None:
            raise RuntimeError('ServiceLock already held')
        self.directory.mkdir(parents=True, exist_ok=True)
        f = open(self.directory / '.workshop-v3.lock', 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            elif os.name == 'posix':
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                raise RuntimeError('OS-backed service locking is unsupported on this platform')
        except OSError as exc:
            f.close()
            raise ProgramError('SERVICE_LOCKED', 'directory', '此資料目錄已由另一個引擎使用。') from exc
        except BaseException:
            f.close()
            raise
        self._file = f
        return self

    def __exit__(self, exc_type, exc, tb):
        f, self._file = self._file, None
        if f is not None:
            try:
                if os.name == 'nt':
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            finally:
                f.close()


class EngineStore:
    def __init__(self, path: Path):
        if not isinstance(path, Path):
            raise TypeError('path must be a Path')
        self.path = path
        with closing(self._connect()) as c, c:
            c.execute('CREATE TABLE IF NOT EXISTS v3_decks (id TEXT NOT NULL, version INTEGER NOT NULL, deck TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY(id, version))')
            c.execute('CREATE TABLE IF NOT EXISTS v3_archived_decks (id TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(id, version))')
            c.execute('CREATE TABLE IF NOT EXISTS v3_profiles (id TEXT PRIMARY KEY, profile TEXT NOT NULL, revision INTEGER NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS v3_runs (id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, binding TEXT NOT NULL, revision INTEGER NOT NULL, plan TEXT NOT NULL, state TEXT NOT NULL, status TEXT NOT NULL)')
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS v3_one_active ON v3_runs((1)) WHERE status IN ('running','paused','needs_reconcile')")
            c.execute('CREATE TABLE IF NOT EXISTS v3_receipts (run_id TEXT NOT NULL, request_id TEXT NOT NULL, request TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(run_id, request_id))')

        self.activity = ActivityJournal(self._connect)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def has_active_run(self):
        return self.active_run_summary() is not None

    def active_run_summary(self):
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT id, status, json_extract(plan, '$.profile.name') FROM v3_runs "
                "WHERE status IN ('running','paused','needs_reconcile') LIMIT 1"
            ).fetchone()
            return {"id": row[0], "status": row[1], "name": row[2]} if row else None

    @staticmethod
    def _run(row):
        return {'id': row[0], 'revision': row[1], 'plan': json.loads(row[2]), 'state': json.loads(row[3])}

    def list_decks(self):
        with closing(self._connect()) as c:
            rows = c.execute(
                'SELECT d.deck, d.evidence, a.id IS NOT NULL FROM v3_decks AS d '
                'LEFT JOIN v3_archived_decks AS a ON a.id = d.id AND a.version = d.version ORDER BY d.id, d.version'
            )
            results = []
            for document, raw_evidence, archived in rows:
                evidence = json.loads(raw_evidence)
                status = 'archived' if archived else 'available' if evidence.get('validated') is True else 'invalid'
                results.append({'deck': json.loads(document), 'evidence': evidence, 'status': status})
            return results

    def set_archived(self, deck_id, version, archived, *, work_id=None):
        with closing(self._connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            return self.archive_on(c, deck_id, version, archived, work_id=work_id)

    def archive_on(self, c, deck_id, version, archived, *, work_id=None):
        key = (deck_id, version)
        row = c.execute('SELECT evidence FROM v3_decks WHERE id=? AND version=?', key).fetchone()
        if row is None:
            raise ProgramError('UNKNOWN_DECK_VERSION', 'deck_version', '找不到要變更狀態的固定組合版本。')
        if work_id is not None:
            self.activity.transition(c, work_id, ('archiving',), 'archived' if archived else 'restored', target=key)
        if archived:
            c.execute('INSERT OR IGNORE INTO v3_archived_decks VALUES (?, ?)', key)
            return 'archived'
        c.execute('DELETE FROM v3_archived_decks WHERE id=? AND version=?', key)
        return 'available' if json.loads(row[0]).get('validated') is True else 'invalid'

    def read_deck(self, deck_id, version):
        with closing(self._connect()) as c:
            row = c.execute('SELECT deck FROM v3_decks WHERE id=? AND version=?', (deck_id, version)).fetchone()
            return json.loads(row[0]) if row else None

    def publish(self, deck, evidence, *, work_id=None):
        with closing(self._connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            return self.publish_on(c, deck, evidence, work_id=work_id)

    def publish_on(self, c, deck, evidence, *, work_id=None):
        _object(deck, 'deck')
        key = identifier(deck.get('id'), 'deck.id')
        version = integer(deck.get('version'), 'deck.version', 1, 2**53 - 1)
        d, e = _json(deck, 'deck'), _json(evidence, 'evidence')
        old = c.execute('SELECT deck, evidence FROM v3_decks WHERE id=? AND version=?', (key, version)).fetchone()
        if old and old != (d, e):
            raise ProgramError('DECK_CONFLICT', 'deck.version', '此組合版本已有不同內容。')
        if not old:
            c.execute('INSERT INTO v3_decks VALUES (?, ?, ?, ?)', (key, version, d, e))
        if work_id is not None:
            self.activity.transition(c, work_id, ('publishing',), 'published', target=(key, version))
        return {'deck': json.loads(d), 'evidence': json.loads(e)}

    def list_profiles(self):
        with closing(self._connect()) as c:
            return [{'profile': json.loads(p), 'revision': r} for p, r in c.execute('SELECT profile, revision FROM v3_profiles ORDER BY id')]

    def get_profile(self, id):
        with closing(self._connect()) as c:
            row = c.execute('SELECT profile, revision FROM v3_profiles WHERE id=?', (id,)).fetchone()
            return {'profile': json.loads(row[0]), 'revision': row[1]} if row else None

    def put_profile(self, profile, expected_revision):
        _object(profile, 'profile')
        key = identifier(profile.get('id'), 'profile.id')
        p = _json(profile, 'profile')
        with closing(self._connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            old = c.execute('SELECT revision, profile FROM v3_profiles WHERE id=?', (key,)).fetchone()
            if (old is None and expected_revision not in (None, 0)) or (old is not None and expected_revision != old[0]):
                raise ProgramError('STALE_PROFILE', 'expected_revision', '設定已更新，請重新讀取。')
            pins = {(item['id'], item['deck_id'], item['deck_version'])
                    for item in (json.loads(old[1]).get('instances', []) if old else [])}
            for item in profile.get('instances', []):
                pin = item['id'], item['deck_id'], item['deck_version']
                if pin not in pins and c.execute(
                    'SELECT 1 FROM v3_archived_decks WHERE id=? AND version=?', pin[1:]
                ).fetchone():
                    raise ProgramError('ARCHIVED_DECK', f"profile.instances.{item['id']}", '已封存版本僅保留既有引用。')
            revision = old[0] + 1 if old else 1
            c.execute('INSERT INTO v3_profiles VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET profile=excluded.profile, revision=excluded.revision', (key, p, revision))
        return {'profile': json.loads(p), 'revision': revision}

    def start(self, request_id, binding, plan, state, expected_profile_revision, *, expected_predecessor=None):
        identifier(request_id, 'request_id')
        _object(binding, 'binding')
        b, p, s = _json(binding, 'binding'), _json(plan, 'plan'), _state(state)
        with closing(self._connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT id, revision, plan, state, binding FROM v3_runs WHERE request_id=?', (request_id,)).fetchone()
            if row:
                if row[4] != b:
                    raise ProgramError('REQUEST_CONFLICT', 'request_id', '請求識別已用於不同內容。')
                return self._run(row)
            key = identifier(binding.get('profile_id'), 'binding.profile_id')
            profile = c.execute('SELECT revision FROM v3_profiles WHERE id=?', (key,)).fetchone()
            if profile is None or profile[0] != expected_profile_revision:
                raise ProgramError('STALE_PROFILE', 'expected_profile_revision', '設定已更新或不存在。')
            if expected_predecessor is not None:
                last = self._latest(c, key)
                actual = (last['id'], last['revision']) if last else ()
                if actual != expected_predecessor:
                    raise ProgramError('STALE_CARRYOVER', 'preview_id', '前批帳本已更新，請重新預檢。')
            if state['status'] not in _ACTIVE:
                raise ProgramError('INVALID_STATUS', 'state.status', '啟動狀態必須是活動狀態。')
            if c.execute("SELECT 1 FROM v3_runs WHERE status IN ('running','paused','needs_reconcile')").fetchone():
                raise ProgramError('ACTIVE_RUN', 'state.status', '已有活動批次。')
            run_id = uuid4().hex
            c.execute('INSERT INTO v3_runs VALUES (?, ?, ?, 1, ?, ?, ?)', (run_id, request_id, b, p, s, state['status']))
            return {'id': run_id, 'revision': 1, 'plan': json.loads(p), 'state': json.loads(s)}

    def get_started(self, request_id):
        with closing(self._connect()) as c:
            row = c.execute('SELECT id, revision, plan, state, binding FROM v3_runs WHERE request_id=?', (request_id,)).fetchone()
            return {'binding': json.loads(row[4]), 'run': self._run(row)} if row else None

    def get_run(self, id):
        with closing(self._connect()) as c:
            row = c.execute('SELECT id, revision, plan, state FROM v3_runs WHERE id=?', (id,)).fetchone()
            return self._run(row) if row else None

    def list_runs(self):
        with closing(self._connect()) as c:
            return [self._run(row) for row in c.execute('SELECT id, revision, plan, state FROM v3_runs ORDER BY rowid DESC LIMIT 30')]

    def _latest(self, connection, profile_id):
        row = connection.execute("SELECT id, revision, plan, state FROM v3_runs "
                                 "WHERE json_extract(binding, '$.profile_id')=? ORDER BY rowid DESC LIMIT 1",
                                 (profile_id,)).fetchone()
        return self._run(row) if row else None

    def latest_run(self, profile_id):
        with closing(self._connect()) as connection:
            return self._latest(connection, profile_id)

    def change(self, run_id, request_id, expected_revision, payload, transform):
        identifier(request_id, 'request_id')
        request = _json({'expected_revision': expected_revision, 'payload': payload}, 'request')
        with closing(self._connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT id, revision, plan, state FROM v3_runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise ProgramError('UNKNOWN_RUN', 'run_id', '找不到執行批次。')
            receipt = c.execute('SELECT request, result FROM v3_receipts WHERE run_id=? AND request_id=?', (run_id, request_id)).fetchone()
            if receipt:
                if receipt[0] != request:
                    raise ProgramError('REQUEST_CONFLICT', 'request_id', '請求識別已用於不同內容。')
                return json.loads(receipt[1])
            run = self._run(row)
            if run['revision'] != expected_revision:
                raise ProgramError('STALE_RUN', 'expected_revision', '執行狀態已更新，請重新讀取。')
            state = transform(run)
            s = _state(state)
            if state['status'] in _ACTIVE and c.execute("SELECT 1 FROM v3_runs WHERE id<>? AND status IN ('running','paused','needs_reconcile')", (run_id,)).fetchone():
                raise ProgramError('ACTIVE_RUN', 'state.status', '已有活動批次。')
            result = {'id': run_id, 'revision': expected_revision + 1, 'plan': json.loads(row[2]), 'state': json.loads(s)}
            c.execute('UPDATE v3_runs SET revision=?, state=?, status=? WHERE id=?', (result['revision'], s, state['status'], run_id))
            c.execute('INSERT INTO v3_receipts VALUES (?, ?, ?, ?)', (run_id, request_id, request, _json(result, 'receipt')))
            return result

    def mark_interrupted(self, reason="service_restart"):
        with closing(self._connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            rows = c.execute("SELECT id, state FROM v3_runs WHERE status IN ('running','paused')").fetchall()
            for run_id, raw in rows:
                state = json.loads(raw)
                state['status'] = 'needs_reconcile'
                state['recovery'] = {'reason': reason, 'cursor': state.get('cursor', 0)}
                c.execute("UPDATE v3_runs SET state=?, status='needs_reconcile', revision=revision+1 WHERE id=?", (_json(state, 'state'), run_id))
            return len(rows)
