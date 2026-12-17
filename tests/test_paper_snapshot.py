import json
from pathlib import Path
import subprocess
import sys


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def cli(module, *args):
    return subprocess.run([sys.executable, "-I", "-m", module, *args],
                          capture_output=True, check=False, text=True)


def test_export_verify_reopen_old_snapshot_and_migrate_plain_status(tmp_path):
    plan = tmp_path / "plan.json"
    target = EXAMPLES / "tw-fixture-v1.json"
    scenario = EXAMPLES / "tw-oco-exit.json"
    journal = tmp_path / "paper.sqlite"
    compiled = cli("steamer_card_engine", "author", "compile", "--deck",
                   str(EXAMPLES / "tw-oco-deck.toml"), "--out", str(plan), "--json")
    assert compiled.returncode == 0, compiled.stdout
    arguments = ["--journal", str(journal), "--account", "example",
                 "--plan", str(plan), "--target", str(target), "--scenario", str(scenario)]
    runner = "steamer_card_engine.paper_snapshot"
    before = tmp_path / "before.json"
    after = tmp_path / "after.json"
    pause = cli("steamer_card_engine", "replay", "evaluate", *arguments, "--stop-after", "3",
                "--json")
    assert pause.returncode == 0, pause.stdout
    original_journal = journal.read_bytes()
    original_export = cli(runner, "export", *arguments, "--out", str(before))
    assert original_export.returncode == 0, original_export.stderr
    original_bytes = before.read_bytes()
    assert journal.read_bytes() == original_journal

    resume = cli("steamer_card_engine", "replay", "evaluate", *arguments, "--json")
    assert resume.returncode == 0, resume.stdout
    subsequent_export = cli(runner, "export", *arguments, "--out", str(after))
    assert subsequent_export.returncode == 0, subsequent_export.stderr
    conflict = cli(runner, "export", *arguments, "--out", str(before))
    assert conflict.returncode == 2
    assert before.read_bytes() == original_bytes

    previous = json.loads(cli(runner, "inspect", str(before)).stdout)
    current = json.loads(cli(runner, "inspect", str(after)).stdout)
    assert [doc["snapshot"]["status"]["journal_generation"] for doc in (previous, current)] == [1, 2]
    assert previous["snapshot"]["snapshot_hash"] != current["snapshot"]["snapshot_hash"]

    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(previous["snapshot"]["status"]), encoding="utf-8")
    normalized = json.loads(cli(runner, "inspect", str(legacy)).stdout)
    assert normalized == {**previous, "legacy_status": True}

    tampered = previous["snapshot"]
    tampered["status"]["cash"] = "99"
    before.write_text(json.dumps(tampered), encoding="utf-8")
    invalid = cli(runner, "inspect", str(before))
    assert invalid.returncode == 3
    assert json.loads(invalid.stdout)["diagnostics"][0]["code"] == "SNAPSHOT_HASH_MISMATCH"
