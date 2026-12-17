"""Declarative card compiler for the offline execution path."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import tomllib
from typing import Any

from steamer_card_engine.taiwan_market import BOARD_LOT

COMPILER_VERSION = "0.1.0"
PLAN_SCHEMA = "steamer-offline-plan/v1"
MARKET = "TW"
SESSION = BOARD_LOT
PRICE_UNIT = "TWD_per_share"
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}")


@dataclass(slots=True)
class ProgramError(Exception):
    code: str
    path: str
    message: str
    file: str | None = None
    line: int | None = None
    column: int | None = None

    def diagnostic(self) -> dict[str, str | int | None]:
        return {
            "code": self.code, "path": self.path, "message": self.message, "severity": "error",
            "file": self.file, "line": self.line, "column": self.column,
        }


def digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def table(value: Any, path: str, required: str, optional: str = "") -> dict:
    if not isinstance(value, dict):
        raise ProgramError("EXPECTED_TABLE", path, "Expected a table")
    known = set(required.split()) | set(optional.split())
    if unknown := sorted(value.keys() - known):
        raise ProgramError("UNKNOWN_FIELD", f"{path}.{unknown[0]}", "Unknown field")
    if missing := sorted(set(required.split()) - value.keys()):
        raise ProgramError("REQUIRED_FIELD", f"{path}.{missing[0]}", "Required field")
    return value


def named(value: Any, path: str) -> dict:
    if not isinstance(value, dict) or not value:
        raise ProgramError("EXPECTED_TABLE", path, "Expected a non-empty table")
    if any(not NAME.fullmatch(key) for key in value):
        raise ProgramError("INVALID_NAME", path, "Expected simple names without dots")
    return value


def identifier(value: Any, path: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ProgramError("INVALID_IDENTIFIER", path, "Expected an identifier")
    return value


def choice(value: Any, path: str, *accepted: str) -> str:
    if value not in accepted:
        raise ProgramError("UNSUPPORTED_VALUE", path, f"Expected one of: {', '.join(accepted)}")
    return value


def integer(value: Any, path: str, minimum: int = 1, maximum: int = 1_000_000) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProgramError("INVALID_INTEGER", path, f"Expected integer {minimum} through {maximum}")
    return value


def price(value: Any, path: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,8})?", value):
        raise ProgramError("INVALID_DECIMAL", path, "Expected a string with a positive decimal")
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise ProgramError("INVALID_DECIMAL", path, "Invalid decimal price") from error
    if amount <= 0:
        raise ProgramError("INVALID_DECIMAL", path, "Price must be positive")
    return format(amount.normalize(), "f")


def _ref(ref: Any, prefix: str, entries: dict, path: str) -> str:
    if not isinstance(ref, str) or not ref.startswith(prefix) or ref[len(prefix):] not in entries:
        raise ProgramError("UNRESOLVED_REFERENCE", path, f"Expected a declared {prefix} reference")
    return ref[len(prefix):]


def _keys(value: Any, names: dict, path: str, *, all_required: bool) -> dict:
    return table(value, path, " ".join(names) if all_required else "",
                 "" if all_required else " ".join(names))


def _located(error: ProgramError, path: Path, source: str) -> ProgramError:
    if error.file is not None:
        return error
    error.file = path.name
    bits = error.path.split(".")[1:]
    heading = ".".join(bits[:-1])
    leaf = bits[-1] if bits else ""
    current = ""
    card_index = -1
    for number, line in enumerate(source.splitlines(), 1):
        if re.match(r"\s*\[\[cards\]\]", line):
            card_index += 1
            current = f"cards.{card_index}"
        elif match := re.match(r"\s*\[([^\]]+)\]", line):
            current = match[1]
            if current.startswith("cards.") and card_index >= 0:
                current = f"cards.{card_index}." + current.removeprefix("cards.")
        elif leaf and current == heading and re.match(rf"\s*{re.escape(leaf)}\s*=", line):
            error.line, error.column = number, len(line) - len(line.lstrip()) + 1
            break
        else:
            continue
        if current == heading or current == ".".join(bits):
            error.line, error.column = number, 1
    return error


def _toml(path: Path) -> tuple[str, dict]:
    text = path.read_text(encoding="utf-8-sig")
    try:
        return text, tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        location = re.search(r"\(at line (\d+), column (\d+)\)", str(error))
        line, col = map(int, location.groups()) if location else (None, None)
        raise ProgramError("INVALID_TOML", "source", str(error), path.name, line, col) from error


def _parameters(declarations: Any, overrides: dict) -> tuple[dict, dict[str, str]]:
    specs = named(declarations, "card.parameters")
    _keys(overrides, specs, "instance.parameters", all_required=False)
    values, units = {}, {}
    for name, value in specs.items():
        key = f"card.parameters.{name}"
        spec = table(value, key, "type unit default", "min max")
        kind = choice(spec["type"], f"{key}.type", "decimal", "integer")
        unit = PRICE_UNIT if kind == "decimal" else "lot"
        choice(spec["unit"], f"{key}.unit", unit)
        raw = overrides.get(name, spec["default"])
        if kind == "decimal":
            table(spec, key, "type unit default")
            price(spec["default"], f"{key}.default")
            values[name] = price(raw, key)
        else:
            low = integer(spec.get("min", 1), f"{key}.min")
            high = integer(spec.get("max", 1_000_000), f"{key}.max", low)
            integer(spec["default"], f"{key}.default", low, high)
            values[name] = integer(raw, key, low, high)
        units[name] = unit
    return values, units


def _value(ref: Any, values: dict, units: dict, unit: str, path: str) -> str | int:
    key = _ref(ref, "parameters.", values, path)
    if units[key] != unit:
        raise ProgramError("UNIT_MISMATCH", path, f"Expected {unit}, got {units[key]}")
    return values[key]


def compile_card(
    path: Path, instance_id: str | None, bindings: dict, overrides: dict,
) -> tuple[dict, str]:
    source, document = _toml(path)
    try:
        card = table(
            document, "card",
            "schema_version id version kind market session symbols parameters inputs rules intents lifecycle",
            "constraints",
        )
        choice(card["schema_version"], "card.schema_version", "1")
        choice(card["kind"], "card.kind", "trade")
        choice(card["market"], "card.market", MARKET)
        choice(card["session"], "card.session", SESSION)
        card_id = identifier(card["id"], "card.id")
        version = identifier(card["version"], "card.version")
        symbols = named(card["symbols"], "card.symbols")
        _keys(bindings, symbols, "instance.symbols", all_required=True)
        for name, spec in symbols.items():
            key = f"card.symbols.{name}"
            choice(table(spec, key, "type")["type"], f"{key}.type", "tw_equity")
            identifier(bindings[name], f"instance.symbols.{name}")
        values, units = _parameters(card["parameters"], overrides)
        if "constraints" in card:
            pair = table(card["constraints"], "card.constraints", "less_than")["less_than"]
            if not isinstance(pair, list) or len(pair) != 2:
                raise ProgramError("INVALID_CONSTRAINT", "card.constraints.less_than",
                                   "Expected two price references")
            low, high = (_value(x, values, units, PRICE_UNIT, "card.constraints.less_than")
                         for x in pair)
            if Decimal(low) >= Decimal(high):
                raise ProgramError("CONSTRAINT_FAILED", "card.constraints.less_than",
                                   "Lower price must be below upper price")
        inputs = {}
        for name, value in named(card["inputs"], "card.inputs").items():
            key = f"card.inputs.{name}"
            spec = table(value, key, "symbol field unit value_max_age_ms match_kind")
            choice(spec["field"], f"{key}.field", "last_trade_price")
            choice(spec["match_kind"], f"{key}.match_kind", "regular_trade")
            choice(spec["unit"], f"{key}.unit", PRICE_UNIT)
            max_age = integer(spec["value_max_age_ms"], f"{key}.value_max_age_ms", 0, 86_400_000)
            inputs[name] = {
                "symbol": bindings[_ref(spec["symbol"], "symbols.", symbols, f"{key}.symbol")],
                "max_age_ms": max_age,
            }
        intents = {}
        for name, value in named(card["intents"], "card.intents").items():
            key = f"card.intents.{name}"
            spec = table(value, key, "symbol side quantity price_type limit_price time_in_force")
            choice(spec["price_type"], f"{key}.price_type", "limit")
            choice(spec["time_in_force"], f"{key}.time_in_force", "ROD")
            intents[name] = {
                "symbol": bindings[_ref(spec["symbol"], "symbols.", symbols, f"{key}.symbol")],
                "side": choice(spec["side"], f"{key}.side", "buy", "sell"),
                "lots": _value(spec["quantity"], values, units, "lot", f"{key}.quantity"),
                "limit_price": _value(spec["limit_price"], values, units, PRICE_UNIT,
                                      f"{key}.limit_price"),
            }
        rules = {}
        for name, value in named(card["rules"], "card.rules").items():
            key = f"card.rules.{name}"
            spec = table(value, key, "operator left right emit")
            rules[name] = {
                "input": inputs[_ref(spec["left"], "inputs.", inputs, f"{key}.left")],
                "operator": choice(spec["operator"], f"{key}.operator", "gte", "lte"),
                "threshold": _value(spec["right"], values, units, PRICE_UNIT, f"{key}.right"),
                "intent": intents[_ref(spec["emit"], "intents.", intents, f"{key}.emit")],
            }
        life = table(card["lifecycle"], "card.lifecycle",
                     "exclusive initial_match repeat_policy on_confirmed_rejection")
        choice(life["initial_match"], "card.lifecycle.initial_match", "eligible")
        choice(life["repeat_policy"], "card.lifecycle.repeat_policy", "stop_on_trigger")
        choice(life["on_confirmed_rejection"], "card.lifecycle.on_confirmed_rejection",
               "pause_and_explain")
        order = life["exclusive"]
        if not isinstance(order, list) or len(order) != len(rules):
            raise ProgramError("INVALID_EXCLUSIVE_GROUP", "card.lifecycle.exclusive",
                               "List all rule references in priority order")
        names = [_ref(ref, "rules.", rules, "card.lifecycle.exclusive") for ref in order]
        if len(set(names)) != len(names):
            raise ProgramError("INVALID_EXCLUSIVE_GROUP", "card.lifecycle.exclusive",
                               "A rule can only appear once")
        return {
            "id": instance_id or card_id,
            "card_id": card_id,
            "version": version,
            "rules": [{"id": key, **rules[key]} for key in names],
        }, hashlib.sha256(source.encode("utf-8")).hexdigest()
    except ProgramError as error:
        raise _located(error, path, source) from None


def compile_plan(
    *, card: Path | None = None, deck: Path | None = None, bindings: dict | None = None,
    parameters: dict | None = None,
) -> dict:
    source_hashes = {}
    if deck is None:
        if card is None:
            raise ProgramError("REQUIRED_FIELD", "source", "Specify a card or deck")
        compiled, source_hash = compile_card(card, None, bindings or {}, parameters or {})
        cards = [compiled]
        deck_id = compiled["id"]
        source_hashes["card:" + compiled["id"]] = source_hash
    else:
        if bindings or parameters:
            raise ProgramError("DECK_OVERRIDES", "source", "Set bindings and parameters in the deck")
        source, data = _toml(deck)
        try:
            spec = table(data, "deck", "schema_version id market session cards")
            choice(spec["schema_version"], "deck.schema_version", "1")
            choice(spec["market"], "deck.market", MARKET)
            choice(spec["session"], "deck.session", SESSION)
            deck_id = identifier(spec["id"], "deck.id")
            if not isinstance(spec["cards"], list) or not 1 <= len(spec["cards"]) <= 256:
                raise ProgramError("INVALID_CARD_COUNT", "deck.cards", "Expected 1 to 256 cards")
            cards = []
            for index, entry in enumerate(spec["cards"]):
                key = f"deck.cards.{index}"
                item = table(entry, key, "id template symbols", "parameters")
                instance_id = identifier(item["id"], f"{key}.id")
                if "card:" + instance_id in source_hashes:
                    raise ProgramError("DUPLICATE_INSTANCE", f"{key}.id", "Instance ID already used")
                if not isinstance(item["template"], str) or not item["template"].endswith(".toml"):
                    raise ProgramError("INVALID_TEMPLATE", f"{key}.template", "Expected a TOML file")
                template = (deck.parent / item["template"]).resolve()
                if Path(item["template"]).is_absolute() or not template.is_relative_to(
                    deck.parent.resolve()
                ):
                    raise ProgramError("INVALID_TEMPLATE", f"{key}.template",
                                       "Template must be below the deck directory")
                compiled, source_hash = compile_card(
                    template, instance_id, item["symbols"], item.get("parameters", {}),
                )
                cards.append(compiled)
                source_hashes["card:" + instance_id] = source_hash
        except ProgramError as error:
            raise _located(error, deck, source) from None
        source_hashes["deck"] = hashlib.sha256(source.encode("utf-8")).hexdigest()
    plan = {"id": deck_id, "market": MARKET, "session": SESSION, "cards": cards}
    return {
        "schema": PLAN_SCHEMA, "compiler_version": COMPILER_VERSION,
        "source_hashes": source_hashes, "plan_id": digest(plan), "plan": plan,
    }


def load_plan(payload: Any) -> dict:
    artifact = table(payload, "artifact", "schema compiler_version source_hashes plan_id plan")
    choice(artifact["schema"], "artifact.schema", PLAN_SCHEMA)
    choice(artifact["compiler_version"], "artifact.compiler_version", COMPILER_VERSION)
    plan = table(artifact["plan"], "plan", "id market session cards")
    if artifact["plan_id"] != digest(plan):
        raise ProgramError("PLAN_HASH_MISMATCH", "artifact.plan_id", "Plan content has changed")
    identifier(plan["id"], "plan.id")
    choice(plan["market"], "plan.market", MARKET)
    choice(plan["session"], "plan.session", SESSION)
    if not isinstance(plan["cards"], list) or not 1 <= len(plan["cards"]) <= 256:
        raise ProgramError("INVALID_CARD_COUNT", "plan.cards", "Expected 1 to 256 cards")
    ids = set()
    for data in plan["cards"]:
        card = table(data, "card", "id card_id version rules")
        name = identifier(card["id"], "card.id")
        if name in ids:
            raise ProgramError("DUPLICATE_INSTANCE", "card.id", "Instance ID already used")
        ids.add(name)
        identifier(card["card_id"], "card.card_id")
        identifier(card["version"], "card.version")
        if not isinstance(card["rules"], list) or not card["rules"]:
            raise ProgramError("INVALID_RULES", "card.rules", "Expected a list of rules")
        rules = set()
        for item in card["rules"]:
            rule = table(item, "rule", "id input operator threshold intent")
            name = identifier(rule["id"], "rule.id")
            if name in rules:
                raise ProgramError("DUPLICATE_RULE", "rule.id", "Rule ID already used")
            rules.add(name)
            choice(rule["operator"], "rule.operator", "gte", "lte")
            price(rule["threshold"], "rule.threshold")
            feed = table(rule["input"], "rule.input", "symbol max_age_ms")
            identifier(feed["symbol"], "rule.input.symbol")
            integer(feed["max_age_ms"], "rule.input.max_age_ms", 0, 86_400_000)
            intent = table(rule["intent"], "rule.intent", "symbol side lots limit_price")
            choice(intent["side"], "rule.intent.side", "buy", "sell")
            identifier(intent["symbol"], "rule.intent.symbol")
            integer(intent["lots"], "rule.intent.lots")
            price(intent["limit_price"], "rule.intent.limit_price")
    hashes = artifact["source_hashes"]
    expected = {"card:" + card_id for card_id in ids}
    if not isinstance(hashes, dict) or set(hashes) not in (expected, expected | {"deck"}):
        raise ProgramError("INVALID_SOURCE_HASHES", "artifact.source_hashes",
                           "Expected a source fingerprint for each card and optional deck")
    for key, value in hashes.items():
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ProgramError("INVALID_SOURCE_HASH", f"artifact.source_hashes.{key}",
                               "Expected a lowercase SHA-256 fingerprint")
    return artifact
