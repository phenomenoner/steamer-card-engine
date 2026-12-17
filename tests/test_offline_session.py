import json
from pathlib import Path
import subprocess
import sys


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def cli(*args):
    return subprocess.run([sys.executable, "-I", "-m", "steamer_card_engine", *args],
                          capture_output=True, check=False, text=True)


def test_synthetic_account_and_subscriptions_recover_on_second_cli_process(tmp_path):
    plan = tmp_path / "plan.json"
    compiled = cli("author", "compile", "--deck", str(EXAMPLES / "tw-oco-deck.toml"),
                   "--out", str(plan), "--json")
    assert compiled.returncode == 0, compiled.stdout
    journal = tmp_path / "orders.sqlite"
    replay = (
        "replay", "evaluate", "--plan", str(plan),
        "--target", str(EXAMPLES / "tw-stock-target.json"),
        "--scenario", str(EXAMPLES / "tw-stock-session.json"),
        "--journal", str(journal), "--account", "paper-tw", "--json",
    )
    wrong_account = list(replay)
    wrong_account[wrong_account.index("--account") + 1] = "alternate"
    rejected = cli(*wrong_account)
    assert rejected.returncode == 3
    assert json.loads(rejected.stdout)["diagnostics"][0]["code"] == "PAPER_ACCOUNT_MISMATCH"
    assert not journal.exists()

    pause = cli(*replay, "--stop-after", "16")
    assert pause.returncode == 0, pause.stdout
    checkpoint = json.loads(pause.stdout)
    assert checkpoint["status"] == "paused"
    assert checkpoint["orders"][0]["state"] == "working"
    assert checkpoint["orders"][0]["remaining_shares"] == 2000

    resume = cli(*replay)
    assert resume.returncode == 0, resume.stdout
    outcome = json.loads(resume.stdout)
    trace = {row["event_id"]: row for row in outcome["trace"] if row["kind"] != "paper_order"}
    assert trace["login-timeout"]["outcome"] == "login_timeout"
    assert trace["select-before-login"]["reason"] == "not_connected"
    assert trace["init-failed"]["outcome"] == "credential_init_failed"
    assert trace["wrong-account"]["reason"] == "account_mismatch"
    assert trace["subscribe-primary"]["state"] == "subscribed"
    assert trace["subscribe-shared"]["state"] == "shared"
    assert trace["subscribe-shared"]["subscriptions_used"] == 1
    assert trace["odd-lot-over-budget"]["state"] == "subscription_limit"
    assert trace["unsubscribed-stock"]["reason"] == "stream_not_subscribed"
    assert trace["trial-quote"]["reason"] == "ineligible_session_or_match"
    assert trace["old-quote"]["reason"] == "stale_quote"
    assert trace["no-volume"]["reason"] == "invalid_trade_volume"
    assert trace["offline-quote"]["reason"] == "account_not_selected"
    assert trace["reselect"]["restored_subscriptions"] == 1
    assert trace["prior-connection"]["reason"] == "quote_from_previous_session"
    ready = [row for row in outcome["trace"] if row["kind"] == "ready_quote"]
    assert [row["age_ms"] for row in ready] == [100, 10]
    assert [row["generation"] for row in ready] == [1, 2]
    assert outcome["counts"]["paper_order"] == 1
    assert outcome["counts"]["paper_fill"] == 1
    assert outcome["orders"][0]["order_id"] == checkpoint["orders"][0]["order_id"]
    assert outcome["orders"][0]["state"] == "partially_filled"
    assert outcome["orders"][0]["remaining_shares"] == 1000
    assert outcome["journal_generation"] == 2
    assert outcome["broker_mutations"] == 0
