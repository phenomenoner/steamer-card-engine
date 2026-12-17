from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

from steamer_card_engine.card_program import compile_plan, digest


EXAMPLES = Path(__file__).resolve().parents[1] / "examples/offline"


def run(*args):
    result = subprocess.run([sys.executable, "-m", "steamer_card_engine.plan_registry", *map(str, args)],
                            capture_output=True, text=True, check=False)
    assert result.stderr == ""
    return result.returncode, json.loads(result.stdout)


def test_cli_import_preview_duplicate_tamper_export(tmp_path):
    source = tmp_path / "plan.json"
    registry = tmp_path / "registry"
    artifact = compile_plan(card=EXAMPLES / "tw-oco.toml", bindings={"position_symbol": "DEMO_A"})
    source.write_text(json.dumps(artifact), encoding="utf-8")
    code, imported = run("import", "--registry", registry, "--file", source)
    assert code == 0 and imported["status"] == "imported"
    identity = imported["artifact_id"]
    code, duplicate = run("import", "--registry", registry, "--file", source)
    assert code == 0 and duplicate["status"] == "duplicate" and duplicate["artifact_id"] == identity
    changed = deepcopy(artifact)
    changed["plan"]["cards"][0]["version"] = "0.2.0"
    changed["plan"]["cards"][0]["rules"][0]["threshold"] = "106"
    changed["plan_id"] = digest(changed["plan"])
    changed["source_hashes"][next(iter(changed["source_hashes"]))] = "a" * 64
    source.write_text(json.dumps(changed), encoding="utf-8")
    assert run("import", "--registry", registry, "--file", source)[0] == 2
    code, diff = run("preview", "--registry", registry, "--file", source, "--base", identity)
    assert code == 0 and diff["differences"]["semantic_id"]["before"] != diff["differences"]["semantic_id"]["after"]
    assert diff["differences"]["cards"][0]["after"]["version"] == "0.2.0"
    assert diff["differences"]["source_hashes"]["before"] != diff["differences"]["source_hashes"]["after"]
    assert run("import", "--registry", registry, "--file", source, "--base", identity)[0] == 2
    code, updated = run("import", "--registry", registry, "--file", source, "--base", identity,
                        "--preview-id", diff["preview_id"])
    assert code == 0 and updated["status"] == "imported" and updated["artifact_id"] != identity
    assert len(list(registry.glob("*.json"))) == 2
    exported = tmp_path / "export.json"
    assert run("export", "--registry", registry, "--id", identity, "--out", exported)[0] == 0
    assert json.loads(exported.read_text(encoding="utf-8")) == artifact
    assert run("export", "--registry", registry, "--id", identity, "--out", exported)[0] == 2
    assert json.loads(exported.read_text(encoding="utf-8")) == artifact
    changed["plan"]["cards"][0]["version"] = "tampered"
    source.write_text(json.dumps(changed), encoding="utf-8")
    code, rejected = run("import", "--registry", registry, "--file", source)
    assert code == 2 and rejected["diagnostics"][0]["code"] == "PLAN_HASH_MISMATCH"
    assert len(list(registry.glob("*.json"))) == 2


def test_corrupt_stored_artifact_rejected_on_export(tmp_path):
    artifact = compile_plan(card=EXAMPLES / "tw-oco.toml", bindings={"position_symbol": "DEMO_A"})
    source = tmp_path / "plan.json"
    source.write_text(json.dumps(artifact), encoding="utf-8")
    registry = tmp_path / "registry"
    _, imported = run("import", "--registry", registry, "--file", source)
    stored = registry / (imported["artifact_id"] + ".json")
    changed = deepcopy(artifact)
    changed["source_hashes"][next(iter(changed["source_hashes"]))] = "a" * 64
    stored.write_text(json.dumps(changed), encoding="utf-8")
    code, _ = run("export", "--registry", registry, "--id", imported["artifact_id"], "--out", tmp_path / "out.json")
    assert code == 2 and not (tmp_path / "out.json").exists()


def test_verification_records_bind_the_imported_plan_and_the_fixture(tmp_path):
    artifact = compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")
    source = tmp_path / "plan.json"
    source.write_text(json.dumps(artifact), encoding="utf-8")
    registry = tmp_path / "registry"
    _, imported = run("import", "--registry", registry, "--file", source)
    out = tmp_path / "verified.json"
    args = ("verify", "--registry", registry, "--id", imported["artifact_id"], "--target",
            EXAMPLES / "tw-fixture-v1.json", "--scenario", EXAMPLES / "tw-oco-exit.json")
    code, verified = run(*args, "--out", out)
    assert code == 0 and verified["broker_mutations"] == 0
    assert verified == json.loads(out.read_bytes())
    assert verified["verification_hash"] == digest({
        key: value for key, value in verified.items() if key != "verification_hash"
    })
    assert run(*args, "--out", out)[0] == 2
    assert verified == json.loads(out.read_bytes())
