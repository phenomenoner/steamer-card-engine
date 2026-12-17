"""Shared authoring validation, typed discovery and fixed execution identity."""

from copy import deepcopy

from .card_program import ProgramError, choice, digest, identifier, integer, table
from . import smart_catalog, superpy_contract as broker
from .workshop_plan import CAPABILITIES, CARD_SCHEMA, DECK_SCHEMA, SERVICES, parameters, preview_card
from .workshop_v3_plan import MAX_INSTANCES, card_catalog, compile_flow, normalize_profile

BUILD = "0.4.0"
SUGGESTION = "steamer-workshop-suggestion/v1"
VERSION_LIMIT = 2**53 - 1
PRESET_KEYS = "schema id version title base values".split()
SUPPORTED_WRITES = ("deck", "preset", "archive-deck", "restore-deck", "archive-preset", "restore-preset")
RULES = "steamer-v4-sim/"+broker.RULES

CARD_BEHAVIOR = {
    "liquidity": {"description": "先用標的參考價篩選，再按目前選股集合提供的成交量由大到小排序。量相同時依標的代碼排序。",
                  "ranking": "volume_desc_symbol_asc"},
    "touch": {"description": "收到有成交量的行情，報價大於等於觸發價時，對第一個可送出的符合標的建立一筆紙上買單。",
              "price_comparison": "gte", "orders_per_node": 1},
    "volume": {"description": "報價大於等於觸發價且單筆成交達門檻時，對第一個可送出的符合標的建立一筆紙上買單。",
               "price_comparison": "gte", "volume_window": "single_trade", "orders_per_node": 1},
}


def version(value, path):
    return integer(value, path, 1, VERSION_LIMIT)


def plain_text(value, path, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or not value.isprintable():
        raise ProgramError("INVALID_TEXT", path, f"請輸入 1～{limit} 字的單行文字。")
    return value.strip()


def preset_document(document):
    validated = preview_card(document)
    broker.check_card(validated["base"],SERVICES[validated["base"]],validated["values"],"preset")
    validated["title"] = plain_text(validated["title"], "preset.title", 42)
    return {key: validated[key] for key in PRESET_KEYS}


def deck_document(document, resolve):
    """Keep the V3 runtime document readable and record separately how it was authored."""
    source = deepcopy(table(document, "deck", "schema id name version scope cards connections", "presentation"))
    source["name"] = plain_text(source["name"], "deck.name", 42)
    nodes = source["cards"]
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 64:
        raise ProgramError("ITEM_COUNT", "deck.cards", "允許 1～64 個卡牌節點。")
    resolved = deepcopy(source)
    references = {}
    for index, (node, compiled) in enumerate(zip(nodes, resolved["cards"], strict=True)):
        path = f"deck.cards.{index}"
        table(node, path, "id card values", "scope preset preset_ref")
        key = identifier(node["id"], f"{path}.id")
        if "preset_ref" not in node:
            if "preset" in node:
                node["preset"] = preset_document(node["preset"])
                compiled["preset"] = node["preset"]
            continue
        if "preset" in node:
            raise ProgramError("PRESET_CONFLICT", path, "請選用固定樣板，或提供內嵌樣板。")
        ref = table(node["preset_ref"], f"{path}.preset_ref", "id version")
        name = identifier(ref["id"], f"{path}.preset_ref.id")
        rev = version(ref["version"], f"{path}.preset_ref.version")
        row = resolve(name, rev)
        if row is None or row["status"] != "available":
            raise ProgramError("PRESET_UNAVAILABLE", f"{path}.preset_ref", "樣板版本已封存或找不到。")
        preset = row["preset"]
        if node["card"] != preset["base"]:
            raise ProgramError("INCOMPATIBLE_PRESET", f"{path}.card", "樣板卡型與節點不同。")
        override = table(node["values"], f"{path}.values", "", " ".join(preset["values"]))
        compiled.pop("preset_ref")
        compiled["values"] = {**preset["values"], **override}
        compiled["preset"] = preset
        references[key] = {"id": name, "version": rev, "digest": row["digest"]}
    flow = compile_flow(resolved)
    actual = {node["id"]: node["values"] for node in flow["plan"]["cards"]}
    for node, compiled in zip(nodes, resolved["cards"], strict=True):
        normalized = actual[node["id"]]
        node["values"] = {field: normalized[field] for field in node["values"]}
        compiled["values"] = normalized
    execution = deepcopy(flow["plan"])
    for key in ("id", "name", "version"):
        execution.pop(key)
    for node in execution["cards"]:
        node.pop("preset", None)
    requirements=broker.inspect_plan(flow["plan"])
    return {"document": source, "deck": resolved, "plan": flow["plan"],"broker":requirements,
            "execution_fingerprint": digest([execution,requirements]), "preset_refs": references}


def _unit(field):
    return {
        "count": "檔", "price": "元", "min": "元", "max": "元", "quantity": "張",
        "lots": "張", "profit": "%", "stop": "%", "minute": "分", "coverage": "%",
    }.get(field, "無單位")


def field_catalog():
    cards = card_catalog()
    for card in cards:
        if card["id"] in CARD_BEHAVIOR:
            card["behavior"] = CARD_BEHAVIOR[card["id"]]
        card["fields"] = [
            {**field, "id": f"card.{card['id']}.values.{field['key']}", "type": "decimal-string",
             "required": True, "default": field["value"], "unit": field.get("unit", _unit(field["key"])),
             "ui": {"component": "number", "section": "卡牌參數"}, "suggestion_allowed": card["superpy"]["supported"]}
            for field in card["fields"]
        ]
    return cards


def describe_fields():
    return {
        "deck": {"schema": DECK_SCHEMA, "required": ["schema", "id", "name", "version", "scope", "cards", "connections"],
                 "node": {"required": ["id", "card", "values"], "one_of_optional": ["preset", "preset_ref"],
                          "preset_ref": {"id": "identifier", "version": "positive-integer"},
                          "values": "卡型欄位的十進位字串，引用樣板時可只提供明示覆寫"},
                 "connection": {"from": ["card", "port"], "to": ["card", "port"], "card": "節點 ID"},
                 "presentation": {"summary": {"required": False, "max_length": 240, "section": "組合摘要"},
                                  "notes": {"required": False, "max_length": 240, "section": "卡牌補充", "keys": "節點 ID"},
                                  "derived": ["接線圖", "卡牌效果", "內建封面"], "cover_input": False}},
        "preset": {"schema": CARD_SCHEMA, "required": PRESET_KEYS, "title_max_length": 42},
        "suggestion": {"schema": SUGGESTION, "required": ["schema", "instances"],
                       "optional": ["base_revision", "notes"],
                       "instance": ["id", "deck_id", "deck_version", "overrides"],
                       "max_instances": MAX_INSTANCES},
        "sessions": {key: {"executable": row["executable"], "cards": [c for c in row["cards"]
                       if row["executable"] and broker.card_info(c,SERVICES[c])["supported"]]}
                     for key, row in CAPABILITIES.items()},
        "glossary": {"preset": "卡牌樣板", "default": "欄位預設值", "workspace": "工坊",
                     "compile": "檢查參數和接線", "dry-run": "合成資料隔離演練", "Intent": "紙上委託意圖",
                     "PaperOrderRef": "紙上委託紀錄", "fill": "紙上成交", "publish": "上架至組合目錄"},
    }


def preview_suggestion(document, profile, revision, read_deck):
    suggestion = table(document, "suggestion", "schema instances", "base_revision notes")
    choice(suggestion["schema"], "suggestion.schema", SUGGESTION)
    if "notes" in suggestion:
        plain_text(suggestion["notes"], "suggestion.notes", 240)
    if "base_revision" in suggestion and version(suggestion["base_revision"], "suggestion.base_revision") != revision:
        raise ProgramError("STALE_PROFILE", "suggestion.base_revision", "設定已更新，請重新選取目標並核對差異。")
    result = normalize_profile({**profile, "instances": suggestion["instances"], "allocations": []})
    for member in result["instances"]:
        row = read_deck(member["deck_id"], member["deck_version"])
        if row is None or row["status"] != "available":
            raise ProgramError("DECK_UNAVAILABLE", "suggestion.instances", "指定的組合版本無法採用。")
        plan = compile_flow(row["deck"])["plan"]
        if not plan["executable"]:
            raise ProgramError("DECK_UNAVAILABLE", "suggestion.instances", "指定的組合只能試編譯。")
        by_id = {node["id"]: node for node in plan["cards"]}
        for node_id, override in member["overrides"].items():
            path = f"suggestion.instances.{member['id']}.overrides.{node_id}"
            base = by_id.get(node_id)
            if base is None:
                raise ProgramError("UNKNOWN_OVERRIDE_NODE", path, "組合版本沒有這個節點。")
            table(override, path, "", " ".join(base["values"]))
            base["values"]=parameters(base["card"], {**base["values"], **override}, path)
        requirements = broker.inspect_plan(plan, source=profile["source"] if profile["source"] in broker.SOURCES else None,
                                           path=f"suggestion.instances.{member['id']}")
        if requirements["source"] == broker.SMART and profile["source"] not in (broker.SMART, smart_catalog.SOURCE):
            raise ProgramError("SUPERPY_SOURCE", "profile.source", "請先由操作者選擇 SuperPy 本機模擬・跨日智慧單。")
    # The suggestion can replace the instance list only. Keep account policy and allocation
    # exactly as entered and surface a conflict if the new instances would orphan allocation.
    profile_after = normalize_profile({**profile, "instances": result["instances"]})
    before = {item["id"]: item for item in profile.get("instances", [])}
    after = {item["id"]: item for item in profile_after["instances"]}
    for allocation in profile_after["allocations"]:
        key = allocation["instance"]
        if before.get(key) != after[key]:
            raise ProgramError("ALLOCATION_REVIEW_REQUIRED", "profile.allocations", "此實例已有部位分配，請先由操作者核對。")
    changes = [{"label": key, "before": before.get(key), "after": after.get(key)}
               for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]
    return {"profile": profile_after, "changes": changes, "expected_revision": revision}
