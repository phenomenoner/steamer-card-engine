"""Typed workshop graphs and immutable multi-deck paper plans."""

from copy import deepcopy

from . import smart_catalog, superpy_contract as broker
from .card_program import ProgramError, choice, digest, identifier, integer, table
from .workshop_plan import CARDS, CAPABILITIES, PORTS, SERVICES, blueprint_graph, compile_graph, default_deck, number

FLOW_SCHEMA = "steamer-workshop-flow/v3"
PROFILE_SCHEMA = "steamer-workshop-profile/v3"
BATCH_SCHEMA = "steamer-workshop-batch/v3"
MAX_INSTANCES = 12

EFFECTS = {
    **smart_catalog.EFFECTS,
    "liquidity": "selection", "watchlist": "selection", "shortPool": "selection",
    "touch": "paper_order", "volume": "paper_order", "short": "paper_order",
    "exit": "paper_order", "timed": "paper_order", "cover": "paper_order",
    "inventory": "account_view", "intraday": "account_view", "ownership": "account_view",
    "imbalance": "signal", "journal": "local_notification",
}
SHAREABLE = frozenset({"liquidity", "watchlist", "shortPool", "sectorPool", "volumePool"})

DATA_TYPES = {
    "ConditionalSignal": ("event", "symbol", "causal"),
    "OrderProgress": ("event", "lot", "confirmed_only"),
    "TradingCalendar": ("snapshot", "day", "explicit"),
    "PoolSnapshot": ("snapshot", "symbol", "until_expiry"),
    "AccountPositionView": ("snapshot", "lot", "confirmed_only"),
    "StrategyPositionView": ("snapshot", "lot", "confirmed_only"),
    "SignalEvent": ("event", "price", "causal"),
    "Intent": ("event", "lot", "causal"),
    "PaperOrderRef": ("event", "order", "causal"),
    "StageReceipt": ("event", "receipt", "causal"),
    "Notification": ("event", "notice", "causal"),
}


def _port(kind):
    frequency, unit, availability = DATA_TYPES[kind]
    return {"type": kind, "version": 1, "frequency": frequency, "unit": unit, "availability": availability}


def card_catalog():
    return [{"id": key, **info, "effect": EFFECTS[key], "shareable": key in SHAREABLE,
             "inputs": {port: _port(kind) for port, kind in PORTS[key][0].items()},
             "outputs": {port: _port(kind) for port, kind in {**PORTS[key][1], "receipt": "StageReceipt"}.items()},
             "superpy": broker.card_info(key,SERVICES[key]),
             "services": list(SERVICES[key])} for key, info in CARDS.items()]


def builtin_decks():
    from .workshop_plan import BLUEPRINTS, DECK_SCHEMA, PAPER_SCOPE

    for key in BLUEPRINTS:
        yield blueprint_graph(key, default_deck(key))
    yield from smart_catalog.examples(CARDS, PORTS, DECK_SCHEMA, PAPER_SCOPE)


def compile_flow(document):
    compiled = compile_graph(document)
    flow = compiled["plan"]
    by_id = {node["id"]: node for node in flow["cards"]}
    for wire in flow["connections"]:
        if by_id[wire["to"]["card"]]["card"] != "ocoChild":
            continue
        parent = by_id[wire["from"]["card"]]
        consumers = [w for w in flow["connections"] if w["from"] == wire["from"]]
        if parent["card"] != "limitBuy" or parent["values"]["lots"] != "1" or len(consumers) != 1:
            raise ProgramError("OCO_PARENT_REQUIRED", "deck.connections",
                               "成交後二擇一須獨占一張限價買進的成交量，請核對母單張數與分支。")
    for node in flow["cards"]:
        card = node["card"]
        node["effect"] = EFFECTS[card]
        node["shareable"] = card in SHAREABLE
        node["ports"] = {side: {port: _port(kind) for port, kind in node[side].items()}
                         for side in ("inputs", "outputs")}
    flow["executable"] = CAPABILITIES[flow["scope"]["session"]]["executable"]
    return {"schema": FLOW_SCHEMA, "flow_id": digest({"schema": FLOW_SCHEMA, "plan": flow}), "plan": flow}


def _title(value, path):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80:
        raise ProgramError("INVALID_TITLE", path, "請提供 1～80 個字的設定名稱。")
    return value.strip()


def normalize_profile(document):
    profile = table(document, "profile", "schema id name source account_mode sharing instances", "allocations")
    choice(profile["schema"], "profile.schema", PROFILE_SCHEMA)
    profile_id = identifier(profile["id"], "profile.id")
    name = _title(profile["name"], "profile.name")
    source = identifier(profile["source"], "profile.source")
    mode = choice(profile["account_mode"], "profile.account_mode", "independent", "shared")
    sharing = profile["sharing"]
    if not isinstance(sharing, bool):
        raise ProgramError("EXPECTED_BOOLEAN", "profile.sharing", "請明確指定是否共用唯讀計算。")
    instances = profile["instances"]
    if not isinstance(instances, list) or not 1 <= len(instances) <= MAX_INSTANCES:
        raise ProgramError("INVALID_INSTANCE_COUNT", "profile.instances", f"每批須選 1～{MAX_INSTANCES} 個組合。")
    members = {}
    for index, item in enumerate(instances):
        path = f"profile.instances.{index}"
        entry = table(item, path, "id deck_id deck_version", "overrides")
        instance = identifier(entry["id"], f"{path}.id")
        if mode == "independent" and instance == "shared":
            raise ProgramError("RESERVED_INSTANCE", f"{path}.id", "此識別保留給共用紙上帳戶。")
        if instance in members:
            raise ProgramError("DUPLICATE_INSTANCE", f"{path}.id", "批次內的組合實例識別須唯一。")
        overrides = entry.get("overrides", {})
        if not isinstance(overrides, dict) or len(overrides) > 64:
            raise ProgramError("INVALID_OVERRIDES", f"{path}.overrides", "參數覆寫須按卡牌節點識別提供。")
        for node, values in overrides.items():
            identifier(node, f"{path}.overrides")
            if not isinstance(values, dict) or len(values) > 16:
                raise ProgramError("INVALID_OVERRIDES", f"{path}.overrides.{node}", "卡牌參數覆寫須為物件。")
        members[instance] = {"id": instance, "deck_id": identifier(entry["deck_id"], f"{path}.deck_id"),
                             "deck_version": integer(entry["deck_version"], f"{path}.deck_version", 1, 2**53 - 1),
                             "overrides": deepcopy(overrides)}
    rows = profile.get("allocations", [])
    if not isinstance(rows, list) or len(rows) > 128 or (rows and mode != "shared"):
        raise ProgramError("INVALID_ALLOCATIONS", "profile.allocations", "部位分配只適用於共用紙上帳戶。")
    allocations = {}
    for i, raw in enumerate(rows):
        path = f"profile.allocations.{i}"
        row = table(raw, path, "instance symbol lots")
        instance = identifier(row["instance"], f"{path}.instance")
        symbol = identifier(row["symbol"], f"{path}.symbol")
        if instance not in members or (instance, symbol) in allocations:
            raise ProgramError("INVALID_ALLOCATION_OWNER", path, "分配須對應唯一的已選實例與標的。")
        allocations[instance, symbol] = {"instance": instance, "symbol": symbol,
                                         "lots": integer(row["lots"], f"{path}.lots", 1, 10000)}
    return {"schema": PROFILE_SCHEMA, "id": profile_id, "name": name, "source": source,
            "account_mode": mode, "sharing": sharing, "instances": [members[key] for key in sorted(members)],
            "allocations": [allocations[key] for key in sorted(allocations)]}


def effective_deck(deck, item):
    graph = deepcopy(deck)
    nodes = {node["id"]: node for node in graph["cards"]}
    for node_id, values in item["overrides"].items():
        path = f"profile.instances.{item['id']}.overrides.{node_id}"
        if node_id not in nodes:
            raise ProgramError("UNKNOWN_OVERRIDE_NODE", path, "組合版本沒有這個卡牌實例。")
        node = nodes[node_id]
        if values.keys() - node["values"].keys():
            raise ProgramError("UNKNOWN_OVERRIDE_FIELD", path, "請調整卡牌公布的參數。")
        node["values"].update(values)
    return graph


def compile_batch(document, resolve, source):
    """Resolve immutable deck versions and return the pinned plans and share candidates."""
    profile = normalize_profile(document)
    if source.get("id") != profile["source"] or not source.get("sourceHash"):
        raise ProgramError("UNAVAILABLE_SOURCE", "profile.source", "回放來源無法核對。")
    members, candidates = [], {}
    pool_budget = 0
    for item in profile["instances"]:
        graph = resolve(item["deck_id"], item["deck_version"])
        if not graph or (graph["id"], graph["version"]) != (item["deck_id"], item["deck_version"]):
            raise ProgramError("UNKNOWN_DECK_VERSION", f"profile.instances.{item['id']}", "找不到固定的組合版本。")
        if smart_catalog.requires_smart(graph) and profile["source"] not in (smart_catalog.SOURCE, broker.SMART):
            raise ProgramError("SMART_TAPE_REQUIRED", f"profile.instances.{item['id']}",
                               f"{item['id']} 請選擇「{broker.SOURCES[broker.SMART]}」或「{smart_catalog.SOURCE_TITLE}」。")
        flow = compile_flow(effective_deck(graph, item))
        if profile["source"] in broker.SOURCES:
            flow["broker"]=broker.inspect_plan(flow["plan"],source=profile["source"],path=f"profile.instances.{item['id']}")
        if not flow["plan"]["executable"]:
            raise ProgramError("UNSUPPORTED_EXECUTION_SCOPE", f"profile.instances.{item['id']}",
                               "此盤別目前只支援接線預檢。")
        allowed = source.get("blueprints")
        if allowed is not None and graph["id"] not in allowed:
            raise ProgramError("UNSUPPORTED_SOURCE_DECK", f"profile.instances.{item['id']}", "該錄檔不涵蓋此組合。")
        members.append({"id": item["id"], "deck_id": item["deck_id"], "deck_version": item["deck_version"], **flow})
        pool_budget += sum(int(number(node["values"]["count"])) for node in flow["plan"]["cards"] if node["shareable"])
        if profile["sharing"]:
            for node in flow["plan"]["cards"]:
                if node["shareable"]:
                    share = digest([node["card_version"], node["values"], flow["plan"]["scope"], source["sourceHash"]])
                    candidates.setdefault(share, []).append({"instance": item["id"], "node": node["id"]})
    plan = {"schema": BATCH_SCHEMA, "profile": profile, "source": deepcopy(source), "members": members,
            "share_candidates": [{"key": key, "consumers": nodes} for key, nodes in sorted(candidates.items())
                                 if len(nodes) > 1],
            "resources": {"instances": len(members), "pool_symbols_upper_bound": pool_budget,
                          "subscriptions_limit": source.get("subscriptionLimit"),
                          "paper_fee_model": "zero_fee/v1",
                          "liquidity": "per_account" if profile["account_mode"] == "independent" else "shared"},
            "account_policy": "shared-paper/v1" if profile["account_mode"] == "shared" else "separate-paper/v1"}
    if profile["source"] in broker.SOURCES:
        plan["broker"]={"target":broker.TARGET, "revision":broker.RULES, "live":False,
                        "requires":sorted({k for m in members for k in m["broker"]["requires"]})}
    return {**plan, "batch_plan_id": digest(plan)}
