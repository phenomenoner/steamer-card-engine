"""Observe a configured synthetic CLI replay without acquiring a writer lease."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from time import time_ns

from .card_program import ProgramError, digest, identifier, integer, load_plan
from .offline_replay import OfflineReplay, check_target, profile_data, replay_result, scenario_data


@dataclass(frozen=True, slots=True)
class PaperStatusSource:
    database: Path
    account: str
    plan: Path
    target: Path
    scenario: Path


@dataclass(slots=True)
class _VerifiedJournal:
    status: dict
    trace: list[dict]
    page: list[dict]
    identity: str


def _read_paper(source: PaperStatusSource, *, after: int = 0, limit: int = 0,
                cursor: str | None = None) -> _VerifiedJournal:
    identifier(source.account, "account")
    artifact = load_plan(json.loads(source.plan.read_text(encoding="utf-8-sig")))
    profile = profile_data(json.loads(source.target.read_text(encoding="utf-8-sig")))
    capability = check_target(artifact, profile)
    if capability["diagnostics"]:
        raise ProgramError("PAPER_TARGET_MISMATCH", "target", "Incompatible paper target")
    scenario = scenario_data(json.loads(source.scenario.read_text(encoding="utf-8-sig")), profile)
    if scenario["origin"] != "synthetic":
        raise ProgramError("PAPER_SOURCE_MISMATCH", "scenario", "Expected a synthetic scenario")
    if "session_fixture" in scenario and scenario["session_fixture"]["account"] != source.account:
        raise ProgramError("PAPER_ACCOUNT_MISMATCH", "account", "Synthetic session account differs")
    identity = digest([artifact["plan_id"], capability["target_profile_hash"], digest(scenario)])
    cursor_id = digest([source.account, identity])
    if cursor is not None and cursor != cursor_id:
        raise ProgramError("PAPER_CURSOR_MISMATCH", "cursor", "Journal inputs differ from the cursor")
    replay = OfflineReplay(artifact, profile, scenario)
    events = scenario["events"]
    uri = source.database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        # Pin both SELECTs to the same committed generation and event prefix.
        db.execute("BEGIN")
        owner = db.execute(
            "SELECT identity, generation, lease_until FROM paper_account_v1 WHERE account=?",
            (source.account,),
        ).fetchone()
        if owner is None:
            raise ProgramError("PAPER_ACCOUNT_MISSING", "account", "Paper account has no journal")
        stored_identity, generation, lease_until = owner
        if (stored_identity != identity or type(generation) is not int or generation < 1
                or type(lease_until) is not int or lease_until < 0):
            raise ProgramError("PAPER_IDENTITY_MISMATCH", "account", "Unverified journal owner")
        observed_ms = time_ns() // 1_000_000
        rows = db.execute(
            "SELECT seq, event_hash, effects FROM paper_event_v1 "
            "WHERE account=? ORDER BY seq LIMIT ?",
            (source.account, len(events) + 1),
        ).fetchall()
    if after > len(rows):
        raise ProgramError("PAPER_CURSOR_AHEAD", "after", "Cursor exceeds the committed journal")
    # The writer can commit again while this observer verifies its snapshot.
    page = []
    for index, (seq, event_hash, effects) in enumerate(rows):
        if seq != index or index >= len(events) or event_hash != digest(events[index]):
            raise ProgramError("PAPER_JOURNAL_MISMATCH", "event", "Unexpected event history")
        before = len(replay.trace)
        replay.feed(events[index])
        observed = replay.trace[before:]
        if effects != json.dumps(observed, sort_keys=True):
            raise ProgramError("PAPER_JOURNAL_MISMATCH", "effects", "Unverified event effects")
        if after <= index < after + limit:
            event = events[index]
            page.append({"sequence": index + 1, "id": event["id"], "at": event["at"],
                         "kind": event["kind"], "effects": observed})
    count = len(rows)
    result = replay_result(artifact, capability, scenario, replay, paused=count < len(events))
    lease = "released"
    if lease_until:
        lease = "active" if lease_until > observed_ms else "expired"
    status = {
        "journal_account": source.account, "journal_generation": generation, "journal_events": count,
        "writer_lease": lease,
        **{key: result[key] for key in (
            "mode", "origin", "plan_id", "scenario_id", "positions", "cash", "orders",
            "broker_mutations",
        )},
    }
    return _VerifiedJournal(status, replay.trace, page, cursor_id)


def read_paper_status(source: PaperStatusSource) -> dict:
    """Verify committed events against their CLI inputs and return the resulting ledger."""
    return _read_paper(source).status


def read_paper_evidence(source: PaperStatusSource) -> tuple[dict, list[dict]]:
    """Return the ledger and verified chronological trace from one committed snapshot."""
    journal = _read_paper(source)
    return journal.status, journal.trace


def read_paper_page(source: PaperStatusSource, *, after: int, limit: int,
                    cursor: str | None = None) -> dict:
    after = integer(after, "after", 0, 2**63 - 1)
    limit = integer(limit, "limit", 1, 200)
    if after and cursor is None:
        raise ProgramError("PAPER_CURSOR_REQUIRED", "cursor", "Resume requires the previous cursor")
    journal = _read_paper(source, after=after, limit=limit, cursor=cursor)
    next_after = after + len(journal.page)
    return {
        "cursor": journal.identity, "next_after": next_after,
        "has_more": next_after < journal.status["journal_events"],
        "events": journal.page,
        "journal_generation": journal.status["journal_generation"],
        "mode": journal.status["mode"],
    }
