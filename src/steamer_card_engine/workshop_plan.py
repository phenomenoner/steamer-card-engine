"""Compile workshop cards and bindings into a content-addressed paper plan."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from importlib.resources import files
import json
from typing import Any

from . import smart_catalog
from .card_program import ProgramError, choice, digest, identifier, integer, table
from .deck_composition import dependency_order
from .taiwan_market import BOARD_LOT, INTRADAY_ODD_LOT, shares_per_unit

CATALOG = json.loads(files(__package__).joinpath("workshop_catalog.json").read_text(encoding="utf-8"))
BLUEPRINTS = {row["id"]: row for row in CATALOG["blueprints"]}
CARDS = {**CATALOG["cards"], **smart_catalog.CARDS}
DECK_SCHEMA = "steamer-workshop-deck/v2"
PLAN_SCHEMA = "steamer-workshop-plan/v2"
PAPER_SCOPE = {"market": "TW", "session": BOARD_LOT}

CAPABILITIES = {
    BOARD_LOT: {"title": "台股整股", "mode": "offline_paper", "data": "workshop-tape",
                "cards": tuple(CARDS), "executable": True},
    INTRADAY_ODD_LOT: {"title": "台股盤中零股", "mode": "offline_paper", "data": "reference-only",
                       "cards": ("liquidity", "watchlist", "journal"), "executable": False},
}


def capability_profiles() -> list[dict]:
    return [{"market": "TW", "session": session, **row, "sharesPerUnit": shares_per_unit(session, 1000)}
            for session, row in CAPABILITIES.items()]


def capability_check(payload) -> dict:
    request = table(payload, "capability", "market session account data", "shares")
    scope = _scope({"market": request["market"], "session": request["session"]}, "capability")
    profile = CAPABILITIES[scope["session"]]
    choice(request["account"], "capability.account", profile["mode"])
    choice(request["data"], "capability.data", profile["data"])
    unit = shares_per_unit(scope["session"], 1000)
    if "shares" in request:
        shares = integer(request["shares"], "capability.shares", 1, 1_000_000_000)
        if shares % unit or scope["session"] == INTRADAY_ODD_LOT and shares >= 1000:
            raise ProgramError("UNIT_MISMATCH", "capability.shares", "股數不符合所選盤別的數量單位。")
    return {**scope, **profile, "sharesPerUnit": unit}


# Each output is a data view or event. The account runtime remains the writer.
PORTS = {
    **smart_catalog.PORTS,
    "liquidity": ({}, {"pool": "PoolSnapshot"}),
    "watchlist": ({}, {"pool": "PoolSnapshot"}),
    "shortPool": ({}, {"pool": "PoolSnapshot"}),
    "touch": ({"pool": "PoolSnapshot"}, {"intent": "Intent"}),
    "volume": ({"pool": "PoolSnapshot"}, {"intent": "Intent"}),
    "inventory": ({}, {"positions": "AccountPositionView"}),
    "intraday": ({}, {"positions": "AccountPositionView"}),
    "exit": ({"positions": "AccountPositionView"}, {"intent": "Intent"}),
    "timed": ({"positions": "AccountPositionView"}, {"intent": "Intent"}),
    "imbalance": ({"pool": "PoolSnapshot"}, {"signal": "SignalEvent"}),
    "short": ({"signal": "SignalEvent"}, {"order": "PaperOrderRef"}),
    "ownership": ({"order": "PaperOrderRef"}, {"positions": "StrategyPositionView"}),
    "cover": ({"positions": "StrategyPositionView"}, {"intent": "Intent"}),
    "journal": ({"upstream": "StageReceipt"}, {"notification": "Notification"}),
}
SERVICES = {
    **smart_catalog.SERVICES,
    "liquidity": ("Universe", "Clock"), "watchlist": ("Universe", "Clock"),
    "shortPool": ("Universe", "Clock"), "touch": ("TradeTick",), "volume": ("TradeTick",),
    "inventory": ("AccountPositionSnapshot",), "intraday": ("ConfirmedFill",),
    "exit": ("TradeTick", "Clock"), "timed": ("TradeTick", "Clock"),
    "imbalance": ("TradeTick", "DepthSnapshot"), "short": ("TradeTick", "DepthSnapshot"),
    "ownership": ("ConfirmedFill", "OrderAcknowledgment"),
    "cover": ("TradeTick", "Clock"), "journal": (),
}
STAGE_IDS = {
    "conditions": ("pool", "entry", "journal"),
    "bubble": ("inventory", "exit", "journal"),
    "depth": ("pool", "score", "entry", "ownership", "cover", "journal"),
}


def number(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("expected a finite decimal")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("expected a finite decimal") from error
    if not parsed.is_finite() or abs(parsed) > 1_000_000_000_000_000:
        raise ValueError("decimal outside supported range")
    return parsed


def _name(value: Any, path: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 42:
        raise ProgramError("INVALID_NAME", path, "組合名稱須為 1～42 個字。")
    return value.strip()


def parameters(card: str, values: Any, path: str) -> dict[str, str]:
    fields = CARDS[card]["fields"]
    params = table(values, path, " ".join(item["key"] for item in fields))
    normalized = {}
    for item in fields:
        raw = params[item["key"]]
        try:
            value = number(raw) if isinstance(raw, str) and 1 <= len(raw) <= 32 else None
        except ValueError:
            value = None
        lower, upper, step = (number(item[key]) for key in ("min", "max", "step"))
        if value is None or not lower <= value <= upper:
            raise ProgramError("INVALID_PARAMETER", f"{path}.{item['key']}",
                               f"{item['label']}須介於 {lower}～{upper}，每次增減 {step}。")
        # Cap the decimal precision before modulo to reject very small exponents cheaply.
        if value.as_tuple().exponent < -12 or (value - lower) % step:
            raise ProgramError("INVALID_PARAMETER", f"{path}.{item['key']}",
                               f"{item['label']}每次增減 {step}。")
        normalized[item["key"]] = format(value.normalize(), "f")
    if card == "shortPool" and number(normalized["min"]) > number(normalized["max"]):
        raise ProgramError("INVALID_RANGE", path, "最低股價須小於或等於最高股價。")
    smart_catalog.validate(card, normalized, path)
    return normalized


CARD_SCHEMA = "steamer-workshop-card/v1"


def preview_card(document: Any, path: str = "card") -> dict:
    """Validate and normalize a preset; execution semantics come from its base card."""
    if not isinstance(document, dict) or any(not isinstance(key, str) for key in document):
        raise ProgramError("EXPECTED_TABLE", path, "Expected an object with string keys")
    card = table(document, path, "schema id version title base values")
    choice(card["schema"], f"{path}.schema", CARD_SCHEMA)
    card_id = identifier(card["id"], f"{path}.id")
    version = integer(card["version"], f"{path}.version", 1, 2**53 - 1)
    title = card["title"]
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 42:
        raise ProgramError("INVALID_NAME", f"{path}.title", "卡片名稱須為 1～42 個字。")
    base = choice(card["base"], f"{path}.base", *CARDS)
    values = card["values"]
    if not isinstance(values, dict) or any(not isinstance(key, str) for key in values):
        raise ProgramError("EXPECTED_TABLE", f"{path}.values", "Expected an object with string keys")
    normalized = {"schema": CARD_SCHEMA, "id": card_id, "version": version,
                  "title": title.strip(), "base": base,
                  "values": parameters(base, values, f"{path}.values")}
    inputs, outputs = PORTS[base]
    return {**normalized, "fingerprint": digest(normalized), "inputs": dict(inputs),
            "outputs": {**outputs, "receipt": "StageReceipt"}, "services": list(SERVICES[base])}


def _preset(declaration: dict, card: str, path: str) -> dict:
    if "preset" not in declaration:
        return {}
    preset = preview_card(declaration["preset"], f"{path}.preset")
    if preset["base"] != card:
        raise ProgramError("INCOMPATIBLE_PRESET", f"{path}.preset.base", "匯入卡的基礎卡與組合階段不相容。")
    return {"preset": preset}


def compile_deck(key: str, spec: Any) -> dict:
    choice(key, "blueprint", *BLUEPRINTS)
    deck = table(spec, key, "name stages version", "notifyFrom" if key == "conditions" else "")
    _name(deck["name"], f"{key}.name")
    integer(deck["version"], f"{key}.version", 1, 2**53 - 1)
    slots = BLUEPRINTS[key]["slots"]
    stages = deck["stages"]
    if not isinstance(stages, list) or len(stages) != len(slots):
        raise ProgramError("INVALID_STAGES", key, "藍圖的階段數與範本不符。")
    for spec_stage, slot in zip(stages, slots, strict=True):
        path = f"{key}.{slot['label']}"
        stage = table(spec_stage, path, "card values", "preset")
        card = stage["card"]
        if card is None and slot.get("optional"):
            table(stage["values"], path, "")
            if "preset" in stage:
                raise ProgramError("INVALID_PRESET", f"{path}.preset", "略過的階段不能引用卡牌版本。")
        elif card not in slot["choices"]:
            raise ProgramError("INVALID_CARD", path, "請選擇與本階段相容的卡。")
        else:
            parameters(card, stage["values"], path)
            _preset(stage, card, path)
    if "notifyFrom" in deck:
        choice(deck["notifyFrom"], f"{key}.notifyFrom", "pool", "entry")
        if stages[-1]["card"] != "journal":
            raise ProgramError("MISSING_CARD", f"{key}.notifyFrom", "請先加入成果通知卡。")
    return deck


def default_deck(key: str) -> dict:
    template = BLUEPRINTS[key]
    stages = []
    for slot in template["slots"]:
        card = None if slot.get("optional") else slot["choices"][0]
        values = {item["key"]: item["value"] for item in CARDS[card]["fields"]} if card else {}
        stages.append({"card": card, "values": values})
    return {"name": template["title"], "version": 1, "stages": stages}


def _endpoint(card: str, port: str) -> dict[str, str]:
    return {"card": card, "port": port}


def blueprint_graph(key: str, spec: Any) -> dict:
    deck = compile_deck(key, spec)
    nodes, wires = [], []
    previous = None
    for stage_id, stage in zip(STAGE_IDS[key], deck["stages"], strict=True):
        card = stage["card"]
        if card is None:
            continue
        nodes.append({"id": stage_id, "card": card, "values": stage["values"],
                      **({"preset": stage["preset"]} if "preset" in stage else {})})
        inputs, _ = PORTS[card]
        if previous and inputs:
            source, source_card = previous
            if card == "journal" and deck.get("notifyFrom") == "pool":
                source, source_card = nodes[0]["id"], nodes[0]["card"]
            _, outputs = PORTS[source_card]
            target_port, target_type = next(iter(inputs.items()))
            source_port = next((port for port, kind in outputs.items() if kind == target_type), None)
            source_port = "receipt" if target_type == "StageReceipt" else source_port
            if source_port is None:
                raise ProgramError("INVALID_PRESET", key, "藍圖的相鄰卡已失去相容接點。")
            wires.append({"from": _endpoint(source, source_port), "to": _endpoint(stage_id, target_port)})
        previous = stage_id, card
    return {"schema": DECK_SCHEMA, "id": key, "name": deck["name"], "version": deck["version"],
            "scope": dict(PAPER_SCOPE), "cards": nodes, "connections": wires}


def _scope(value: Any, path: str, required: dict | None = None) -> dict:
    data = table(value, path, "market session")
    if required:
        for field, expected in required.items():
            if data[field] != expected:
                raise ProgramError("SCOPE_MISMATCH", f"{path}.{field}", f"此紙上計畫只接受 {expected}。")
    else:
        choice(data["market"], f"{path}.market", "TW")
        choice(data["session"], f"{path}.session", *CAPABILITIES)
    return dict(data)


def _rows(value: Any, path: str, *, min_items: int, max_items: int) -> list:
    if not isinstance(value, list) or not min_items <= len(value) <= max_items:
        raise ProgramError("ITEM_COUNT", path, f"允許 {min_items}～{max_items} 個項目。")
    return value


def _check_presentation(value, nodes):
    info = table(value, "deck.presentation", "", "summary notes")
    notes = info.get("notes", {})
    if not isinstance(notes, dict):
        raise ProgramError("EXPECTED_TABLE", "deck.presentation.notes", "卡牌補充說明須以節點識別為索引。")
    for key in notes:
        if key not in nodes:
            raise ProgramError("MISSING_CARD", f"deck.presentation.notes.{key}", "補充說明找不到對應的卡牌。")
    texts = [(f"notes.{key}", note) for key, note in notes.items()]
    if "summary" in info:
        texts.append(("summary", info["summary"]))
    for field, text in texts:
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 240 or not text.isprintable():
            raise ProgramError("INVALID_DESCRIPTION", f"deck.presentation.{field}", "請提供 1～240 字的單行純文字。")


def compile_graph(document: Any) -> dict:
    graph = table(document, "deck", "schema id name version scope cards connections", "presentation")
    choice(graph["schema"], "deck.schema", DECK_SCHEMA)
    scope = _scope(graph["scope"], "deck.scope")
    key = identifier(graph["id"], "deck.id")
    name = _name(graph["name"], "deck.name")
    version = integer(graph["version"], "deck.version", 1, 2**53 - 1)
    nodes = {}
    for index, raw in enumerate(_rows(graph["cards"], "deck.cards", min_items=1, max_items=64)):
        path = f"deck.cards.{index}"
        node = table(raw, path, "id card values", "scope preset")
        node_id = identifier(node["id"], f"{path}.id")
        card = choice(node["card"], f"{path}.card", *CARDS)
        if node_id in nodes:
            raise ProgramError("DUPLICATE_INSTANCE", f"{path}.id", "卡片識別重複。")
        if "scope" in node:
            _scope(node["scope"], f"{path}.scope", scope)
        if card not in CAPABILITIES[scope["session"]]["cards"]:
            raise ProgramError("UNSUPPORTED_CARD_SCOPE", f"{path}.card", "此卡沒有適用於所選盤別的離線能力。")
        inputs, outputs = PORTS[card]
        nodes[node_id] = {
            "id": node_id, "card": card, "card_version": digest({
                "card": card, "definition": CARDS[card], "ports": PORTS[card],
                "services": SERVICES[card], "contract": PLAN_SCHEMA,
            }),
            "values": parameters(card, node["values"], f"{path}.values"),
            "inputs": dict(inputs), "outputs": {**outputs, "receipt": "StageReceipt"},
            "services": list(SERVICES[card]),
            **_preset(node, card, path),
        }
    if "presentation" in graph:
        _check_presentation(graph["presentation"], nodes)
    parents = {node_id: set() for node_id in nodes}
    paths = {}
    connections = []
    connected = set()
    for index, raw in enumerate(_rows(graph["connections"], "deck.connections", min_items=0, max_items=128)):
        path = f"deck.connections.{index}"
        wire = table(raw, path, "from to")
        endpoints = []
        for side, direction in (("from", "outputs"), ("to", "inputs")):
            endpoint_path = f"{path}.{side}"
            endpoint = table(wire[side], endpoint_path, "card port")
            node = identifier(endpoint["card"], f"{endpoint_path}.card")
            port = identifier(endpoint["port"], f"{endpoint_path}.port")
            if node not in nodes:
                raise ProgramError("MISSING_CARD", f"{endpoint_path}.card", "找不到這張卡。")
            if port not in nodes[node][direction]:
                raise ProgramError("MISSING_PORT", f"{endpoint_path}.port", "找不到這個方向的接點。")
            endpoints.append((node, port, nodes[node][direction][port]))
        (source, source_port, output_type), (target, target_port, input_type) = endpoints
        if input_type != output_type:
            raise ProgramError("TYPE_MISMATCH", path, f"{output_type} 無法接到 {input_type}。")
        if (target, target_port) in connected:
            raise ProgramError("DUPLICATE_CONNECTION", f"{path}.to", "輸入接點只能接一個來源。")
        connected.add((target, target_port))
        parents[target].add(source)
        paths.setdefault((source, target), path)
        connections.append({"from": _endpoint(source, source_port), "to": _endpoint(target, target_port),
                            "type": output_type})
    for node_id, node in nodes.items():
        for port in node["inputs"]:
            if (node_id, port) not in connected:
                raise ProgramError("MISSING_CONNECTION", f"deck.cards.{node_id}.inputs.{port}", "缺少必要的接線。")
    order = dependency_order(parents, paths)
    plan = {"id": key, "name": name, "version": version, "scope": scope, "order": order,
            "cards": [nodes[node] for node in order],
            "connections": sorted(connections, key=lambda wire: (wire["to"]["card"], wire["to"]["port"]))}
    return {"schema": PLAN_SCHEMA, "plan_id": digest({"schema": PLAN_SCHEMA, "plan": plan}), "plan": plan}


def pool_symbols(snapshot: dict, available_at: str, path: str) -> list[str]:
    try:
        start, end, now = (datetime.fromisoformat(value) for value in (
            snapshot["as_of"], snapshot["expires_at"], available_at
        ))
        if any(value.utcoffset() is None for value in (start, end, now)) or start >= end:
            raise ValueError("invalid availability window")
    except (KeyError, TypeError, ValueError) as error:
        raise ProgramError("INVALID_SNAPSHOT_INTERVAL", path, "股池須有有效的可見與到期時間。") from error
    if now < start:
        raise ProgramError("FUTURE_SNAPSHOT", path, "股池尚未到可見時間。")
    if now >= end:
        raise ProgramError("EXPIRED_SNAPSHOT", path, "股池已過期。")
    symbols = _rows(snapshot.get("symbols"), path, min_items=0, max_items=256)
    selected = [identifier(symbol, path) for symbol in symbols]
    if len(set(selected)) != len(selected):
        raise ProgramError("DUPLICATE_SYMBOL", path, "股池含重複標的。")
    return selected
