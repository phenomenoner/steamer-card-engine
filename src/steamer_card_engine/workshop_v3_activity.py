"""Public receipts of author work. Only the engine can record a published deck."""
from contextlib import closing
import json
from time import time
from uuid import uuid4

from .card_program import ProgramError

DRAFT_LEASE_SECONDS = 300
LIVE = ("drafting", "compiling", "testing", "publishing", "archiving")
RECENT_LIMIT = 24
_COLUMNS = "id, title, stage, updated, deck_id, version, detail, trail"


def _record(row):
    return dict(zip(_COLUMNS.split(", "), (*row[:-1], json.loads(row[-1])), strict=True))


def _title(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or not value.strip().isprintable():
        raise ProgramError("INVALID_WORK_TITLE", "title", "工作名稱請使用 1 至 80 個可顯示字元。")
    return value.strip()


class ActivityJournal:
    def __init__(self, connect):
        self.connect = connect
        with closing(connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS v3_author_work (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, stage TEXT NOT NULL, updated REAL NOT NULL,
                deck_id TEXT, version INTEGER, detail TEXT, trail TEXT NOT NULL)""")

    def interrupt_on_startup(self):
        with closing(self.connect()) as db, db:
            for key, in db.execute("SELECT id FROM v3_author_work WHERE stage IN (?,?,?,?,?)", LIVE).fetchall():
                self.transition(db, key, LIVE, "interrupted", detail="SERVICE_RESTART")

    def snapshot(self):
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT {_COLUMNS} FROM v3_author_work ORDER BY updated DESC, rowid DESC").fetchall()
        records = [_record(row) for row in rows]
        for item in records:
            if item["stage"] == "drafting" and item["updated"] + DRAFT_LEASE_SECONDS <= time():
                item.update(stage="interrupted", detail="HEARTBEAT_EXPIRED")
        return {"jobs": records}

    @staticmethod
    def _expire(db):
        cutoff = time() - DRAFT_LEASE_SECONDS
        db.execute("UPDATE v3_author_work SET stage='interrupted', detail='HEARTBEAT_EXPIRED' "
                   "WHERE stage='drafting' AND updated<=?", (cutoff,))

    def begin(self, title, stage="drafting"):
        title = _title(title)
        key = uuid4().hex
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            db.execute("DELETE FROM v3_author_work WHERE id IN (SELECT id FROM v3_author_work "
                       "WHERE stage NOT IN (?,?,?,?,?) ORDER BY updated DESC, rowid DESC LIMIT -1 OFFSET ?)",
                       (*LIVE, RECENT_LIMIT - 1))
            if stage == "drafting" and db.execute("SELECT count(*) FROM v3_author_work WHERE stage='drafting'").fetchone()[0] >= 32:
                raise ProgramError("ACTIVE_WORK_LIMIT", "work", "同時工作數已滿，請先完成既有工作。")
            db.execute("INSERT INTO v3_author_work VALUES (?,?,?,?,NULL,NULL,NULL,?)",
                       (key, title, stage, time(), json.dumps([stage])))
        return {"id": key, "stage": stage, "lease_seconds": DRAFT_LEASE_SECONDS}

    @staticmethod
    def transition(db, key, expected, stage, *, detail=None, target=None):
        row = db.execute("SELECT stage, updated, trail FROM v3_author_work WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ProgramError("UNKNOWN_WORK", "work", "查無這項作者工作。")
        if row[0] not in expected or (row[0] == "drafting" and stage != "interrupted"
                                     and row[1] + DRAFT_LEASE_SECONDS <= time()):
            raise ProgramError("WORK_STATE_CONFLICT", "work", "工作已結束、逾時或正由引擎處理。請讀回工作狀態。")
        trail = json.loads(row[2])
        if trail[-1] != stage:
            trail = [*trail[-11:], stage]
        deck_id, version = target or (None, None)
        db.execute("UPDATE v3_author_work SET stage=?,updated=?,detail=?,deck_id=coalesce(?,deck_id),"
                   "version=coalesce(?,version),trail=? WHERE id=?",
                   (stage, time(), detail, deck_id, version, json.dumps(trail), key))
        if stage not in LIVE:
            db.execute("DELETE FROM v3_author_work WHERE id IN (SELECT id FROM v3_author_work "
                       "WHERE stage NOT IN (?,?,?,?,?) ORDER BY updated DESC, rowid DESC LIMIT -1 OFFSET ?)",
                       (*LIVE, RECENT_LIMIT))
        return {"id": key, "stage": stage}

    def change(self, key, expected, stage, **fields):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self.transition(db, key, expected, stage, **fields)
