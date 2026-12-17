"""Local content-addressed compiled-plan import, preview and export."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from .artifacts import write_new_json
from .card_program import ProgramError, digest, load_plan
from .offline_replay import check_target, evaluate


ID = re.compile(r"[0-9a-f]{64}")


def read_artifact(path: Path) -> dict:
    return load_plan(json.loads(path.read_text(encoding="utf-8-sig")))


def record_path(registry: Path, identity: str) -> Path:
    if not ID.fullmatch(identity):
        raise ValueError("invalid artifact identity")
    return registry / (identity + ".json")


def read_record(registry: Path, identity: str) -> dict:
    artifact = read_artifact(record_path(registry, identity))
    if digest(artifact) != identity:
        raise ValueError("stored artifact identity mismatch")
    return artifact


def differences(old: dict, new: dict) -> dict:
    before = {c["id"]: c for c in old["plan"]["cards"]}
    after = {c["id"]: c for c in new["plan"]["cards"]}
    ids = sorted(before.keys() | after.keys())
    return {
        "semantic_id": {"before": old["plan_id"], "after": new["plan_id"]},
        "source_hashes": {"before": old["source_hashes"], "after": new["source_hashes"]},
        "compiler_version": {"before": old["compiler_version"], "after": new["compiler_version"]},
        "cards": [{"id": key, "before": before.get(key), "after": after.get(key)}
                  for key in ids if before.get(key) != after.get(key)],
    }


def preview(registry: Path, artifact: dict, base: str) -> dict:
    artifact = load_plan(artifact)
    previous = read_record(registry, base)
    if previous["plan"]["id"] != artifact["plan"]["id"]:
        raise ValueError("base belongs to a different plan")
    result = {"artifact_id": digest(artifact), "base_id": base,
              "differences": differences(previous, artifact)}
    return {**result, "preview_id": digest(result)}


def import_plan(registry: Path, artifact: dict, base: str | None = None,
                preview_id: str | None = None) -> dict:
    artifact = load_plan(artifact)
    identity = digest(artifact)
    path = record_path(registry, identity)
    if path.exists():
        if read_record(registry, identity) != artifact:
            raise ValueError("existing artifact differs")
        return {"status": "duplicate", "artifact_id": identity, "plan_id": artifact["plan_id"]}
    comparison = preview(registry, artifact, base) if base else None
    if comparison is not None and comparison["preview_id"] != preview_id:
        raise ValueError("changed plan requires the matching preview_id")
    if comparison is None and registry.exists():
        for record in registry.glob("*.json"):
            if not ID.fullmatch(record.stem):
                continue
            old = read_record(registry, record.stem)
            if old["plan"]["id"] == artifact["plan"]["id"]:
                raise ValueError("existing plan requires a base for change preview")
    registry.mkdir(parents=True, exist_ok=True)
    try:
        write_new_json(path, artifact)
    except FileExistsError:
        if read_record(registry, identity) != artifact:
            raise ValueError("existing artifact differs") from None
        return {"status": "duplicate", "artifact_id": identity, "plan_id": artifact["plan_id"]}
    return {"status": "imported", "artifact_id": identity, "plan_id": artifact["plan_id"],
            "preview": comparison}


def export_plan(registry: Path, identity: str, destination: Path) -> dict:
    artifact = read_record(registry, identity)
    write_new_json(destination, artifact)
    return {"status": "exported", "artifact_id": identity, "plan_id": artifact["plan_id"]}


def verify_plan(registry: Path, identity: str, target: Path, scenario: Path | None) -> dict:
    artifact = read_record(registry, identity)
    profile = json.loads(target.read_text(encoding="utf-8-sig"))
    result = (
        check_target(artifact, profile) if scenario is None else
        evaluate(artifact, profile, json.loads(scenario.read_text(encoding="utf-8-sig")))
    )
    fields = (
        "status", "plan_id", "target_profile_hash", "scenario_hash", "origin", "counts",
        "broker_mutations", "diagnostics", "failures",
    )
    receipt = {"schema_version": "1", "artifact_id": identity,
               **{key: result[key] for key in fields if key in result}}
    return {**receipt, "verification_hash": digest(receipt)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("import", "preview", "export", "verify"):
        command = sub.add_parser(name)
        command.add_argument("--registry", required=True, type=Path)
        if name in ("export", "verify"):
            command.add_argument("--id", required=True)
            command.add_argument("--out", required=name == "export", type=Path)
            if name == "verify":
                command.add_argument("--target", required=True, type=Path)
                command.add_argument("--scenario", type=Path)
        else:
            command.add_argument("--file", required=True, type=Path)
            command.add_argument("--base", required=name == "preview")
            if name == "import":
                command.add_argument("--preview-id")
    args = parser.parse_args()
    try:
        if args.command == "verify":
            result = verify_plan(args.registry, args.id, args.target, args.scenario)
            if args.out is not None:
                write_new_json(args.out, result)
        elif args.command == "export":
            result = export_plan(args.registry, args.id, args.out)
        else:
            artifact = read_artifact(args.file)
            if args.command == "preview":
                result = {"status": "preview", **preview(args.registry, artifact, args.base)}
            else:
                result = import_plan(args.registry, artifact, args.base, args.preview_id)
        output = {"schema_version": "1", **result}
        code = 4 if result["status"] == "incompatible" else 5 if result["status"] == "scenario_failed" else 0
    except ProgramError as exc:
        output, code = {"schema_version": "1", "status": "invalid",
                        "diagnostics": [exc.diagnostic()]}, 2
    except (OSError, ValueError, TypeError) as exc:
        output, code = {"schema_version": "1", "status": "invalid",
                        "diagnostics": [{"message": str(exc)}]}, 2
    print(json.dumps(output, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
