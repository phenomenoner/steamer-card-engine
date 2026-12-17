"""Offline typed deck wiring preflight; this module does not execute cards."""
from __future__ import annotations

import argparse
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path

from .card_program import ProgramError, identifier, table

SCHEMA = "steamer-deck-composition/v1"
OUTPUT_TYPES = {"selection": "PoolSnapshot", "alert": "SignalEvent", "trade": "Intent"}


def _list(value, path):
    if not isinstance(value, list):
        raise ProgramError("EXPECTED_ARRAY", path, "Expected an array")
    return value


def _time(value, path):
    if not isinstance(value, str):
        raise ProgramError("INVALID_TIME", path, "Expected an offset-aware ISO 8601 timestamp")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.utcoffset() is None:
            raise ValueError("timezone required")
        return result
    except ValueError as exc:
        raise ProgramError("INVALID_TIME", path, "Expected an offset-aware ISO 8601 timestamp") from exc


def _ports(values, path):
    ports = {}
    for index, value in enumerate(_list(values, path)):
        p = f"{path}[{index}]"
        item = table(value, p, "name type scope", "snapshot")
        name = identifier(item["name"], f"{p}.name")
        if name in ports:
            raise ProgramError("DUPLICATE_PORT", f"{p}.name", "Port name is duplicated")
        identifier(item["type"], f"{p}.type")
        scope = table(item["scope"], f"{p}.scope", "market session frequency")
        for key, val in scope.items():
            identifier(val, f"{p}.scope.{key}")
        ports[name] = (item, p)
    return ports


def preflight(document):
    """Validate the standalone v1 wiring format and return deterministic card order."""
    doc = table(document, "deck", "schema fixture_time cards connections")
    if doc["schema"] != SCHEMA:
        raise ProgramError("UNSUPPORTED_SCHEMA", "deck.schema", f"Expected {SCHEMA}")
    now = _time(doc["fixture_time"], "deck.fixture_time")
    cards = {}
    for index, value in enumerate(_list(doc["cards"], "deck.cards")):
        path = f"deck.cards[{index}]"
        card = table(value, path, "id kind inputs outputs")
        name = identifier(card["id"], f"{path}.id")
        if name in cards:
            raise ProgramError("DUPLICATE_CARD", f"{path}.id", "Card ID is duplicated")
        kind = identifier(card["kind"], f"{path}.kind")
        if kind not in OUTPUT_TYPES:
            raise ProgramError("UNKNOWN_CARD_KIND", f"{path}.kind", "Unsupported card kind")
        inputs = _ports(card["inputs"], f"{path}.inputs")
        outputs = _ports(card["outputs"], f"{path}.outputs")
        for port, port_path in inputs.values():
            if "snapshot" in port:
                raise ProgramError("INVALID_SNAPSHOT", f"{port_path}.snapshot", "Snapshots belong to outputs")
        for port, port_path in outputs.values():
            if port["type"] != OUTPUT_TYPES[kind]:
                raise ProgramError("UNSUPPORTED_CARD_OUTPUT", f"{port_path}.type",
                                   f"{kind} cards can output {OUTPUT_TYPES[kind]}")
            if port["type"] == "PoolSnapshot" and "snapshot" not in port:
                raise ProgramError("REQUIRED_FIELD", f"{port_path}.snapshot", "PoolSnapshot requires a fixture snapshot")
            if "snapshot" in port:
                if port["type"] != "PoolSnapshot":
                    raise ProgramError("INVALID_SNAPSHOT", f"{port_path}.snapshot", "Expected PoolSnapshot output")
                snapshot = table(port["snapshot"], f"{port_path}.snapshot", "id generated_at expires_at")
                identifier(snapshot["id"], f"{port_path}.snapshot.id")
                start = _time(snapshot["generated_at"], f"{port_path}.snapshot.generated_at")
                end = _time(snapshot["expires_at"], f"{port_path}.snapshot.expires_at")
                if end <= start:
                    raise ProgramError("INVALID_SNAPSHOT_INTERVAL", f"{port_path}.snapshot.expires_at", "Expiry must follow generation")
                if now < start:
                    raise ProgramError("FUTURE_SNAPSHOT", f"{port_path}.snapshot.generated_at", "Snapshot is not yet available at fixture time")
                if now >= end:
                    raise ProgramError("EXPIRED_SNAPSHOT", f"{port_path}.snapshot.expires_at", "Snapshot has expired at fixture time")
        cards[name] = (inputs, outputs)
    if not cards:
        raise ProgramError("REQUIRED_CARD", "deck.cards", "At least one card is required")
    parents = {name: set() for name in cards}
    edge_paths = {}
    connected = set()
    bindings = []
    for index, value in enumerate(_list(doc["connections"], "deck.connections")):
        path = f"deck.connections[{index}]"
        connection = table(value, path, "from to")
        ends = []
        for side, port_index in (("from", 1), ("to", 0)):
            endpoint = table(connection[side], f"{path}.{side}", "card port")
            card = identifier(endpoint["card"], f"{path}.{side}.card")
            port = identifier(endpoint["port"], f"{path}.{side}.port")
            if card not in cards:
                raise ProgramError("MISSING_CARD", f"{path}.{side}.card", "Card does not exist")
            if port not in cards[card][port_index]:
                raise ProgramError("MISSING_PORT", f"{path}.{side}.port", "Port does not exist in this direction")
            ends.append((card, port, cards[card][port_index][port][0]))
        source, target = ends
        key = (target[0], target[1])
        if key in connected:
            raise ProgramError("DUPLICATE_CONNECTION", f"{path}.to", "Input already has a connection")
        connected.add(key)
        if source[2]["type"] != target[2]["type"]:
            raise ProgramError("TYPE_MISMATCH", path, "Connected port types differ")
        for dimension in ("market", "session", "frequency"):
            if source[2]["scope"][dimension] != target[2]["scope"][dimension]:
                raise ProgramError("SCOPE_MISMATCH", path, f"Connected port {dimension} differs")
        parents[target[0]].add(source[0])
        edge_paths.setdefault((source[0], target[0]), path)
        binding = {"from": connection["from"], "to": connection["to"], "type": source[2]["type"]}
        if "snapshot" in source[2]:
            binding["snapshot_id"] = source[2]["snapshot"]["id"]
        bindings.append(binding)
    for card, (inputs, _) in cards.items():
        for port, (_, path) in inputs.items():
            if (card, port) not in connected:
                raise ProgramError("MISSING_CONNECTION", path, "Input has no connection")
    order = dependency_order(parents, edge_paths)
    bindings.sort(key=lambda row: (row["to"]["card"], row["to"]["port"]))
    return {
        "schema_version": "1", "phase": "deck_preflight", "status": "ok",
        "order": order, "bindings": bindings, "diagnostics": [],
    }


def dependency_order(parents, edge_paths):
    graph = {name: sorted(parents[name]) for name in sorted(parents)}
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError as error:
        before, after = error.args[1][-2:]
        raise ProgramError("DIRECTED_CYCLE", edge_paths[(before, after)],
                           "Connection closes a directed cycle") from error


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f"Invalid constant: {value}")


def decode_composition(data: str | bytes):
    return json.loads(data, object_pairs_hook=_unique_object, parse_constant=_reject_constant)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("file", type=Path, help="typed deck JSON file")
    try:
        args = parser.parse_args(argv)
    except ValueError as exc:
        error = ProgramError("INPUT_ERROR", "arguments", str(exc))
        print(json.dumps({"schema_version": "1", "phase": "deck_preflight", "status": "input_error", "diagnostics": [error.diagnostic()]}, sort_keys=True))
        return 2
    try:
        document = decode_composition(args.file.read_bytes())
        result = preflight(document)
        code = 0
    except ProgramError as exc:
        exc.file = args.file.name
        result = {"schema_version": "1", "phase": "deck_preflight", "status": "invalid", "diagnostics": [exc.diagnostic()]}
        code = 3
    except (OSError, UnicodeError, ValueError) as exc:
        error = ProgramError("INPUT_ERROR", "source", str(exc), args.file.name)
        result = {"schema_version": "1", "phase": "deck_preflight", "status": "input_error", "diagnostics": [error.diagnostic()]}
        code = 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
