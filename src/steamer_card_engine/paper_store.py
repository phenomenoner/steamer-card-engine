"""Local paper replay journal with a fenced writer per account."""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from time import time_ns
from typing import Callable
from uuid import uuid4

from .card_program import ProgramError, digest, identifier, integer
from .offline_replay import OfflineReplay, check_target, profile_data, replay_result, scenario_data


@dataclass(frozen=True, slots=True)
class Writer:
    account: str
    token: str
    generation: int


class PaperJournal:
    def __init__(self, db: sqlite3.Connection, *, now: Callable[[], int] | None = None,
                 lease_ms: int = 30_000) -> None:
        self.db = db
        self.now = now or (lambda: time_ns() // 1_000_000)
        self.lease_ms = lease_ms
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS paper_account_v1 (
                account TEXT PRIMARY KEY,
                identity TEXT NOT NULL,
                token TEXT NOT NULL,
                generation INTEGER NOT NULL,
                lease_until INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS paper_event_v1 (
                account TEXT NOT NULL REFERENCES paper_account_v1(account),
                seq INTEGER NOT NULL,
                event_hash TEXT NOT NULL,
                effects TEXT NOT NULL,
                PRIMARY KEY (account, seq)
            );
        """)

    @contextmanager
    def _transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def claim(self, account: str, identity: str) -> Writer:
        token = uuid4().hex
        with self._transaction():
            now = self.now()
            row = self.db.execute(
                "SELECT identity, generation, lease_until FROM paper_account_v1 WHERE account=?",
                (account,),
            ).fetchone()
            if row is None:
                generation = 1
                self.db.execute("INSERT INTO paper_account_v1 VALUES (?, ?, ?, ?, ?)",
                                (account, identity, token, generation, now + self.lease_ms))
            else:
                prior_identity, prior_generation, lease_until = row
                if prior_identity != identity:
                    raise ProgramError("PAPER_IDENTITY_MISMATCH", "account",
                                       "Account journal belongs to a different replay input")
                if lease_until > now:
                    raise ProgramError("PAPER_OWNER_BUSY", "account", "Paper replay owner is active")
                generation = prior_generation + 1
                self.db.execute(
                    "UPDATE paper_account_v1 SET token=?,generation=?,lease_until=? WHERE account=?",
                    (token, generation, now + self.lease_ms, account),
                )
        return Writer(account, token, generation)

    def append(self, writer: Writer, seq: int, event: dict, effects: list[dict]) -> None:
        with self._transaction():
            now = self.now()
            renewed = self.db.execute(
                "UPDATE paper_account_v1 SET lease_until=? "
                "WHERE account=? AND token=? AND generation=? AND lease_until>?",
                (now + self.lease_ms, writer.account, writer.token, writer.generation, now),
            )
            if renewed.rowcount != 1:
                raise ProgramError("PAPER_OWNER_LOST", "account", "Paper replay owner is stale")
            self.db.execute(
                "INSERT INTO paper_event_v1 VALUES (?, ?, ?, ?)",
                (writer.account, seq, digest(event), json.dumps(effects, sort_keys=True)),
            )

    def release(self, writer: Writer) -> None:
        with self.db:
            self.db.execute(
                "UPDATE paper_account_v1 SET lease_until=0 "
                "WHERE account=? AND token=? AND generation=?",
                (writer.account, writer.token, writer.generation),
            )

    def rows(self, account: str):
        return self.db.execute(
            "SELECT seq,event_hash,effects FROM paper_event_v1 WHERE account=? ORDER BY seq",
            (account,),
        )


def evaluate_journaled(artifact: dict, target: dict, value: dict, database: Path, account: str,
                       *, stop_after: int | None = None) -> dict:
    identifier(account, "account")
    profile = profile_data(target)
    capability = check_target(artifact, profile)
    if capability["diagnostics"]:
        return capability
    scenario = scenario_data(value, profile)
    if "session_fixture" in scenario and scenario["session_fixture"]["account"] != account:
        raise ProgramError("PAPER_ACCOUNT_MISMATCH", "account",
                           "Journal account must match the synthetic session account")
    events = scenario["events"]
    ceiling = len(events)
    if stop_after is not None:
        ceiling = integer(stop_after, "stop_after", 1, len(events))
    identity = digest([artifact["plan_id"], capability["target_profile_hash"], digest(scenario)])
    replay = OfflineReplay(artifact, profile, scenario)
    with closing(sqlite3.connect(database, timeout=2)) as db:
        journal = PaperJournal(db)
        writer = journal.claim(account, identity)
        try:
            consumed = 0
            for seq, event_hash, saved in journal.rows(account):
                if seq != consumed or seq >= len(events) or event_hash != digest(events[seq]):
                    raise ProgramError("PAPER_JOURNAL_MISMATCH", "event",
                                       "Unexpected event history; restore a verified journal")
                before = len(replay.trace)
                replay.feed(events[seq])
                if saved != json.dumps(replay.trace[before:], sort_keys=True):
                    raise ProgramError("PAPER_JOURNAL_MISMATCH", "effects",
                                       "Recomputed event effects differ from stored history")
                consumed += 1
            for seq in range(consumed, ceiling):
                before = len(replay.trace)
                replay.feed(events[seq])
                journal.append(writer, seq, events[seq], replay.trace[before:])
            result = replay_result(artifact, capability, scenario, replay,
                                   paused=max(consumed, ceiling) < len(events))
            return {**result, "journal_account": account, "journal_generation": writer.generation,
                    "journal_events": max(consumed, ceiling)}
        finally:
            journal.release(writer)
