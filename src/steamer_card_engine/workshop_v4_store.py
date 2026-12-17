"""V4 author authority and transactions on the existing workshop SQLite store."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from secrets import token_urlsafe
import sqlite3
from time import monotonic, time
from uuid import uuid4

from .card_program import ProgramError, digest, identifier
from .workshop_v3_store import _json

APPROVAL_SECONDS = 120
REQUEST_SECONDS = 1800
EVIDENCE_SECONDS = 7 * 86400
BUSY_SECONDS = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS v4_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS v4_authors(
    workspace TEXT NOT NULL, id TEXT NOT NULL, label TEXT NOT NULL, credential TEXT NOT NULL UNIQUE,
    revoked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(workspace, id));
CREATE TABLE IF NOT EXISTS v4_presets(
    id TEXT NOT NULL, version INTEGER NOT NULL, document TEXT NOT NULL, digest TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(id, version));
CREATE TABLE IF NOT EXISTS v4_exercises(
    workspace TEXT NOT NULL, author_id TEXT NOT NULL, id TEXT NOT NULL, created INTEGER NOT NULL,
    evidence TEXT NOT NULL, PRIMARY KEY(workspace, author_id, id));
CREATE TABLE IF NOT EXISTS v4_requests(
    workspace TEXT NOT NULL, author_id TEXT NOT NULL, id TEXT NOT NULL, created INTEGER NOT NULL,
    payload TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    epoch TEXT, expires INTEGER, deadline REAL, receipt TEXT, PRIMARY KEY(workspace, author_id, id));
"""


def _credential_hash(value):
    return sha256(value.encode("utf-8")).hexdigest()


def _error(code, path, detail):
    return ProgramError(code, path, detail)


class AuthorStore:
    def __init__(self, engine_store, *, clock=time, elapsed=monotonic):
        self.engine = engine_store
        self.path = engine_store.path
        self.clock = clock
        self.elapsed = elapsed
        self.epoch = uuid4().hex
        with self.connection() as db:
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("The author workspace requires SQLite WAL")
            db.executescript(SCHEMA)
        with self.connection(write=True) as db:
            db.execute("INSERT OR IGNORE INTO v4_metadata VALUES ('identity', ?)", (uuid4().hex,))
            identity = db.execute("SELECT value FROM v4_metadata WHERE key='identity'").fetchone()[0]
        self.workspace_id = digest([identity, os.path.normcase(str(self.path.parent.resolve()))])[:32]

    @contextmanager
    def connection(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=BUSY_SECONDS)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def verify_workspace(self, value):
        if self.workspace_id != value:
            raise _error("WORKSPACE_CONFLICT", "workspace_id", "請重新核對目前連接的工坊。")

    def issue(self, label):
        credential = token_urlsafe(32)
        key = uuid4().hex
        with self.connection(write=True) as db:
            if db.execute("SELECT count(*) FROM v4_authors WHERE workspace=? AND revoked=0",
                          (self.workspace_id,)).fetchone()[0] >= 32:
                raise _error("AUTHOR_CAPACITY", "connections", "作者連接已滿，請撤銷不用的連接。")
            db.execute("INSERT INTO v4_authors VALUES (?,?,?,?,0)",
                       (self.workspace_id, key, label, _credential_hash(credential)))
        return {"id": key, "label": label, "credential": credential}

    def authenticate(self, token):
        if not isinstance(token, str) or not 1 <= len(token) <= 128:
            return None
        with self.connection() as db:
            row = db.execute("SELECT id FROM v4_authors WHERE workspace=? AND credential=? AND revoked=0",
                             (self.workspace_id, _credential_hash(token))).fetchone()
        return None if row is None else row["id"]

    def _require_author(self, db, author):
        if db.execute("SELECT 1 FROM v4_authors WHERE workspace=? AND id=? AND revoked=0",
                      (self.workspace_id, author)).fetchone() is None:
            raise _error("AUTHOR_REVOKED", "author_id", "作者連接已撤銷。")

    def revoke_author(self, author):
        with self.connection(write=True) as db:
            changed = db.execute("UPDATE v4_authors SET revoked=1 WHERE workspace=? AND id=?",
                                 (self.workspace_id, author)).rowcount
            if not changed:
                raise _error("UNKNOWN_AUTHOR", "author_id", "找不到作者連接。")
            db.execute("UPDATE v4_requests SET status='revoked' WHERE workspace=? AND author_id=? "
                       "AND status IN ('pending','approved')", (self.workspace_id, author))
        return {"id": author, "revoked": True}

    @staticmethod
    def _preset(row):
        if row is None:
            return None
        return {"preset": json.loads(row["document"]), "digest": row["digest"],
                "status": "archived" if row["archived"] else "available"}

    def preset(self, key, version):
        with self.connection() as db:
            return self._preset(db.execute("SELECT * FROM v4_presets WHERE id=? AND version=?", (key, version)).fetchone())

    def presets(self):
        with self.connection() as db:
            return [self._preset(row) for row in db.execute("SELECT * FROM v4_presets ORDER BY id, version")]

    def put_exercise(self, author, evidence):
        key = digest(evidence)
        now = int(self.clock())
        with self.connection(write=True) as db:
            self._require_author(db, author)
            db.execute("DELETE FROM v4_exercises WHERE workspace=? AND author_id=? AND created<=?",
                       (self.workspace_id, author, now - EVIDENCE_SECONDS))
            db.execute("INSERT INTO v4_exercises VALUES (?,?,?,?,?) ON CONFLICT(workspace,author_id,id) "
                       "DO UPDATE SET created=excluded.created",
                       (self.workspace_id, author, key, now, _json(evidence, "evidence")))
        return {**evidence, "evidence_id": key, "expires_at": now + EVIDENCE_SECONDS}

    def exercise(self, author, key):
        with self.connection() as db:
            row = db.execute("SELECT evidence FROM v4_exercises WHERE workspace=? AND author_id=? AND id=? AND created>?",
                             (self.workspace_id, author, key, self.clock() - EVIDENCE_SECONDS)).fetchone()
        return None if row is None else json.loads(row[0])

    def _request(self, db, author, key):
        row = db.execute("SELECT * FROM v4_requests WHERE workspace=? AND author_id=? AND id=?",
                         (self.workspace_id, author, key)).fetchone()
        if row is None:
            raise _error("UNKNOWN_REQUEST", "request_id", "找不到此作者的上架請求。")
        return row

    def _status(self, row):
        if row["status"] in ("pending", "approved") and json.loads(row["payload"])["prepared_epoch"] != self.epoch:
            return "interrupted"
        if row["status"] in ("pending", "approved") and row["created"] + REQUEST_SECONDS <= self.clock():
            return "expired"
        if row["status"] == "approved" and (row["epoch"] != self.epoch or row["expires"] <= self.clock()
                                               or row["deadline"] <= self.elapsed()):
            return "pending"
        return row["status"]

    def _view(self, row):
        payload = json.loads(row["payload"])
        return {"request_id": row["id"], "author_id": row["author_id"], "digest": row["digest"],
                "action": payload["action"], "target": payload["target"], "status": self._status(row),
                "title": payload["title"], "document": payload["document"], "base_version": payload.get("base_version"),
                "execution_fingerprint": payload.get("execution_fingerprint"), "expires_at": row["expires"],
                "evidence": payload.get("evidence"), "receipt": json.loads(row["receipt"]) if row["receipt"] else None}

    def overview(self):
        with self.connection() as db:
            authors = [dict(row) | {"revoked": bool(row["revoked"])} for row in db.execute(
                "SELECT id,label,revoked FROM v4_authors WHERE workspace=? ORDER BY revoked, rowid DESC LIMIT 64",
                (self.workspace_id,))]
            requests = [self._view(row) for row in db.execute(
                "SELECT * FROM v4_requests WHERE workspace=? ORDER BY "
                "CASE WHEN status IN ('pending','approved') AND created>? THEN 0 ELSE 1 END, rowid DESC LIMIT 48",
                (self.workspace_id, int(self.clock()) - REQUEST_SECONDS))]
        return {"workspace_id": self.workspace_id, "connections": authors, "requests": requests}

    def status(self, author, key):
        with self.connection() as db:
            self._require_author(db, author)
            return self._view(self._request(db, author, key))

    def queue(self, author, key, payload):
        content_digest = digest({k: v for k, v in payload.items() if k not in ("evidence", "submission_digest")})
        with self.connection(write=True) as db:
            self._require_author(db, author)
            old = db.execute("SELECT * FROM v4_requests WHERE workspace=? AND author_id=? AND id=?",
                             (self.workspace_id, author, key)).fetchone()
            if old is not None:
                if old["digest"] != content_digest:
                    raise _error("REQUEST_CONFLICT", "request_id", "請求識別已綁定其他內容。")
                return self._view(old)
            now = int(self.clock())
            pending = db.execute("SELECT count(*) FROM v4_requests WHERE workspace=? AND created>? "
                                 "AND status IN ('pending','approved')", (self.workspace_id, now - REQUEST_SECONDS)).fetchone()[0]
            if pending >= 32:
                raise _error("REQUEST_CAPACITY", "requests", "待核准請求已滿。")
            db.execute("INSERT INTO v4_requests(workspace,author_id,id,created,payload,digest) VALUES (?,?,?,?,?,?)",
                       (self.workspace_id, author, key, now,
                        _json({**payload, "prepared_epoch": self.epoch}, "request"), content_digest))
            return self._view(self._request(db, author, key))

    def existing_submission(self, author, key, submission_digest):
        with self.connection() as db:
            self._require_author(db, author)
            row = db.execute("SELECT * FROM v4_requests WHERE workspace=? AND author_id=? AND id=?",
                             (self.workspace_id, author, key)).fetchone()
            if row is None:
                return None
            if json.loads(row["payload"])["submission_digest"] != submission_digest:
                raise _error("REQUEST_CONFLICT", "request_id", "請求識別已綁定其他內容。")
            return self._view(row)

    def approval(self, author, key, content_digest, *, approve):
        with self.connection(write=True) as db:
            row = self._request(db, author, key)
            if row["digest"] != content_digest:
                raise _error("REQUEST_CONFLICT", "digest", "審閱內容已變更，請重新讀取。")
            if self._status(row) not in ("pending", "approved"):
                raise _error("REQUEST_FINAL", "request_id", "這個請求已結束。")
            if approve:
                self._require_author(db, author)
            db.execute("UPDATE v4_requests SET status=?,epoch=?,expires=?,deadline=? WHERE workspace=? AND author_id=? AND id=?",
                       ("approved" if approve else "revoked", self.epoch if approve else None,
                        int(self.clock()) + APPROVAL_SECONDS if approve else None,
                        self.elapsed() + APPROVAL_SECONDS if approve else None, self.workspace_id, author, key))
            return self._view(self._request(db, author, key))

    def cancel(self, author, key):
        with self.connection(write=True) as db:
            self._require_author(db, author)
            row = self._request(db, author, key)
            if self._status(row) in ("pending", "approved"):
                db.execute("UPDATE v4_requests SET status='cancelled' WHERE workspace=? AND author_id=? AND id=?",
                           (self.workspace_id, author, key))
            return self._view(self._request(db, author, key))

    def _check_base(self, db, payload, statement):
        key, rev = payload["target"]["id"], payload["target"]["version"]
        latest = db.execute(statement, (key,)).fetchone()[0]
        if latest != payload["base_version"] or (latest is not None and rev <= latest):
            raise _error("VERSION_CONFLICT", "base_version", "目錄已有不同版本，請重新查詢再建立下一版。")

    def _apply(self, db, payload, content_digest):
        from .workshop_v4_contract import RULES, deck_document, preset_document
        from . import superpy_contract, superpy_sim
        action, target = payload["action"], payload["target"]
        key, rev = target["id"], target["version"]
        if action == "preset":
            preset_document(payload["document"])
            self._check_base(db, payload, "SELECT max(version) FROM v4_presets WHERE id=?")
            document = payload["document"]
            db.execute("INSERT INTO v4_presets(id,version,document,digest) VALUES (?,?,?,?)",
                       (key, rev, _json(document, "preset"), digest(document)))
            return "available"
        if action == "deck":
            checked=deck_document(payload["deck"],None)
            proof=payload["evidence"]
            if (proof.get("rules")!=RULES or proof.get("broker",{}).get("revision")!=superpy_contract.RULES
                    or proof.get("execution_fingerprint")!=checked["execution_fingerprint"]
                    or proof.get("source_hash")!=superpy_sim.dataset(checked["broker"]["source"]).source_hash):
                raise _error("EVIDENCE_CONFLICT","evidence_id","模擬規格或組合已變更，請重新演練並送審。")
            self._check_base(db, payload, "SELECT max(version) FROM v3_decks WHERE id=?")
            for reference in payload["preset_refs"].values():
                found = self._preset(db.execute("SELECT * FROM v4_presets WHERE id=? AND version=?",
                                                (reference["id"], reference["version"])).fetchone())
                if found is None or found["status"] != "available" or found["digest"] != reference["digest"]:
                    raise _error("PRESET_CONFLICT", "preset_ref", "引用的樣板已封存或有變動，請重作提案。")
            self.engine.publish_on(db, payload["deck"], {**payload["evidence"], "authoring": {
                "content_digest": content_digest, "execution_fingerprint": payload["execution_fingerprint"],
                "preset_refs": payload["preset_refs"], "execution_equivalent": payload["execution_equivalent"],
            }})
            return "available"
        archive = action.startswith("archive-")
        if action.endswith("preset"):
            changed = db.execute("UPDATE v4_presets SET archived=? WHERE id=? AND version=? AND archived=?",
                                 (int(archive), key, rev, int(not archive))).rowcount
            if not changed:
                raise _error("PRESET_CONFLICT", "target", "樣板狀態已變，請重新讀取。")
            return "archived" if archive else "available"
        previous = db.execute("SELECT 1 FROM v3_archived_decks WHERE id=? AND version=?", (key, rev)).fetchone()
        if bool(previous) == archive:
            raise _error("DECK_CONFLICT", "target", "組合狀態已變，請重新讀取。")
        return self.engine.archive_on(db, key, rev, archive)

    def publish(self, author, key):
        with self.connection(write=True) as db:
            self._require_author(db, author)
            row = self._request(db, author, key)
            if row["receipt"]:
                return json.loads(row["receipt"])
            if self._status(row) != "approved":
                raise _error("APPROVAL_REQUIRED", "request_id", "請操作員核准這次上架。")
            payload = json.loads(row["payload"])
            state = self._apply(db, payload, row["digest"])
            receipt = {"workspace_id": self.workspace_id, "request_id": identifier(key, "request_id"),
                       "author_id": author, "approved_by": "local-operator", "action": payload["action"],
                       "target": payload["target"], "digest": row["digest"], "status": state,
                       "execution_fingerprint": payload.get("execution_fingerprint"), "committed_at": int(self.clock())}
            db.execute("UPDATE v4_requests SET status='published',receipt=? WHERE workspace=? AND author_id=? AND id=?",
                       (_json(receipt, "receipt"), self.workspace_id, author, key))
            return receipt
