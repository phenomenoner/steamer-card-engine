from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.paper_authority import Context, PaperAuthority, _time


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "offline" / "tw-paper-authority.json"


def setup():
    fixture = json.loads(FIXTURE.read_bytes())
    scope = Context.read(fixture["context"])
    return fixture, scope, PaperAuthority(scope, fixture["ttl_ms"])


def test_cli_validates_one_paper_preview():
    result = subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine.paper_authority",
                             str(FIXTURE)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout
    approved = json.loads(result.stdout)
    assert approved["broker_mutations"] == 0 and approved["status"] == "authorized"
    assert approved["account"] == "paper-a" and approved["notional"] == "206000"


def test_replacement_including_same_account_aba_rejects_the_original_preview():
    fixture, scope, gate = setup()
    at = _time(fixture["preview_at"])
    ticket = gate.preview(fixture["request"], at)
    gate.replace(replace(scope, account="paper-b", plan="paper-plan-v2"), at)
    gate.replace(scope, at)
    with pytest.raises(ProgramError) as stale:
        gate.confirm(ticket.id, scope.operator, at)
    assert stale.value.code == "STALE_PREVIEW"
    with pytest.raises(ProgramError) as duplicate:
        gate.preview(fixture["request"], at)
    assert duplicate.value.code == "PAPER_REQUEST_REUSED"
    new_ticket = gate.preview({**fixture["request"], "id": "after-equivalent-replacement"}, at)
    assert gate.confirm(new_ticket.id, scope.operator, at)["generation"] == 3


def test_same_request_can_only_commit_once_across_simultaneous_confirmations():
    fixture, scope, gate = setup()
    at = _time(fixture["preview_at"])
    ticket = gate.preview(fixture["request"], at)
    assert gate.preview(fixture["request"], at + timedelta(milliseconds=1)) == ticket
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: gate.confirm(ticket.id, scope.operator, ticket.expires
                                                        - timedelta(milliseconds=1)), range(2)))
    assert sorted(row["duplicate"] for row in replies) == [False, True]
    assert gate.preview(fixture["request"], ticket.expires) == ticket


def test_expired_preview_and_ineligible_notional_are_refused():
    fixture, scope, gate = setup()
    at = _time(fixture["preview_at"])
    with pytest.raises(ProgramError) as large:
        gate.preview({**fixture["request"], "shares": 3000}, at)
    assert large.value.code == "PAPER_NOTIONAL_EXCEEDED"
    ticket = gate.preview(fixture["request"], at)
    with pytest.raises(ProgramError) as expired:
        gate.confirm(ticket.id, scope.operator, ticket.expires)
    assert expired.value.code == "EXPIRED_PREVIEW"
    gate.replace(replace(scope, mode="observe"), ticket.expires)
    with pytest.raises(ProgramError) as readonly:
        gate.preview({**fixture["request"], "id": "readonly"}, ticket.expires)
    assert readonly.value.code == "PAPER_AUTHORITY_REQUIRED"
