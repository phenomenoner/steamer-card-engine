"""Noninteractive authoring and replay commands."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile

from .card_program import COMPILER_VERSION, ProgramError, compile_plan, load_plan
from .offline_replay import check_target, evaluate


COMMAND_PHASES = {
    ("author", "compile"): "compile",
    ("author", "check-target"): "target",
    ("replay", "evaluate"): "replay",
    ("replay", "compare-offline"): "compare",
}


class CommandInputError(Exception):
    pass


class MachineParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CommandInputError(message)


def add_author_commands(subparsers) -> None:
    command = subparsers.add_parser("compile", help="Compile a declarative card or deck")
    source = command.add_mutually_exclusive_group(required=True)
    source.add_argument("--card", type=Path)
    source.add_argument("--deck", type=Path)
    command.add_argument("--bind", action="append", default=[], metavar="NAME=SYMBOL")
    command.add_argument("--param", action="append", default=[], metavar="NAME=JSON_VALUE")
    command.add_argument("--out", type=Path, required=True)
    command.add_argument("--json", action="store_true", dest="as_json")

    target = subparsers.add_parser("check-target", help="Check a compiled plan against local data")
    target.add_argument("--plan", required=True, type=Path)
    target.add_argument("--target", required=True, type=Path)
    target.add_argument("--json", action="store_true", dest="as_json")


def add_replay_commands(subparsers) -> None:
    replay = subparsers.add_parser("evaluate", help="Evaluate cards with an offline event scenario")
    plans = replay.add_mutually_exclusive_group(required=True)
    plans.add_argument("--plan", type=Path)
    plans.add_argument("--activate-plan", type=Path, action="append", dest="activate_plans")
    replay.add_argument("--target", required=True, type=Path)
    replay.add_argument("--scenario", required=True, type=Path)
    replay.add_argument("--journal", type=Path)
    replay.add_argument("--account")
    replay.add_argument("--stop-after", type=int)
    replay.add_argument("--json", action="store_true", dest="as_json")

    compare = subparsers.add_parser("compare-offline", help="Compare two completed offline replays")
    compare.add_argument("--baseline", required=True, type=Path)
    compare.add_argument("--candidate", required=True, type=Path)
    compare.add_argument("--json", action="store_true", dest="as_json")


def _assignments(bindings: list[str], option: str) -> dict[str, str]:
    result = {}
    for pair in bindings:
        key, sep, value = pair.partition("=")
        if not sep or not key or not value or key in result:
            raise CommandInputError(f"{option} requires unique NAME=VALUE assignments")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise CommandInputError(f"JSON constant {value} is not supported")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=_reject_constant)


def _write_plan(path: Path, artifact: dict) -> None:
    if path.suffix.lower() != ".json":
        raise CommandInputError("--out must name a JSON file")
    pending = None
    try:
        with NamedTemporaryFile(dir=path.parent, encoding="utf-8", delete=False,
                                mode="w", newline="\n") as output:
            pending = Path(output.name)
            json.dump(artifact, output, ensure_ascii=True, sort_keys=True, indent=2)
            output.write("\n")
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def respond(phase: str, payload: dict, *, as_json: bool) -> None:
    result = {"schema_version": "1", "phase": phase, "compiler_version": COMPILER_VERSION, **payload}
    if as_json:
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return
    print(f"{phase}: {result['status']}")
    for error in result.get("diagnostics", []):
        print(f"{error['code']} {error['path']}: {error['message']}", file=sys.stderr)
    if result.get("plan_id"):
        print(f"Plan: {result['plan_id']}")
    if "counts" in result:
        print(json.dumps(result["counts"], sort_keys=True))


def input_error(phase: str, error: Exception, *, as_json: bool) -> int:
    message = error.strerror if isinstance(error, OSError) else str(error)
    respond(phase, {"status": "input_error", "diagnostics": [
        ProgramError("INVALID_INPUT", "input", message or "Cannot read or write input").diagnostic()
    ]}, as_json=as_json)
    return 2


def run(phase: str, args: argparse.Namespace) -> int:
    try:
        if phase == "compile":
            if args.deck and (args.bind or args.param):
                raise CommandInputError("Set bindings and parameters in the deck when using --deck")
            parameters = {
                key: json.loads(value, parse_constant=_reject_constant)
                for key, value in _assignments(args.param, "--param").items()
            }
            artifact = compile_plan(card=args.card, deck=args.deck,
                                    bindings=_assignments(args.bind, "--bind"), parameters=parameters)
            _write_plan(args.out, artifact)
            payload = {"status": "ok", "plan_id": artifact["plan_id"], "diagnostics": [],
                       "card_instances": len(artifact["plan"]["cards"])}
        elif phase == "compare":
            from .offline_compare import compare_replays

            payload = compare_replays(_read_json(args.baseline), _read_json(args.candidate))
        else:
            if phase == "replay" and args.activate_plans:
                from .paper_activation import combine_plans

                artifact, activation = combine_plans(
                    [_read_json(path) for path in args.activate_plans]
                )
            else:
                artifact = load_plan(_read_json(args.plan))
                activation = None
            target = _read_json(args.target)
            if phase == "target":
                payload = check_target(artifact, target)
            else:
                scenario = _read_json(args.scenario)
                if args.journal is not None and args.account is not None:
                    from .paper_store import evaluate_journaled

                    payload = evaluate_journaled(artifact, target, scenario, args.journal,
                                                args.account, stop_after=args.stop_after)
                elif args.journal is not None or args.account is not None or args.stop_after is not None:
                    raise CommandInputError("--journal and --account are required for persistence")
                else:
                    payload = evaluate(artifact, target, scenario)
                if activation is not None:
                    payload["activation"] = activation
    except (OSError, sqlite3.Error, UnicodeError, json.JSONDecodeError, CommandInputError) as error:
        return input_error(phase, error, as_json=args.as_json)
    except ProgramError as error:
        respond(phase, {"status": "invalid", "diagnostics": [error.diagnostic()]},
                as_json=args.as_json)
        return 3
    respond(phase, payload, as_json=args.as_json)
    return {
        "ok": 0, "paused": 0, "incompatible": 4, "scenario_failed": 5, "different": 5,
    }[payload["status"]]
