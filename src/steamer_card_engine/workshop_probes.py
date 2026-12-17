"""Declarative, bounded, offline-only expectations on the actual batch simulation."""

from collections import Counter, defaultdict
from decimal import Decimal

from . import smart_catalog
from .card_program import ProgramError, choice, identifier, integer, price, table
from .workshop_tape import Case, Trade, grid_for, ticks

MAX_PROBES = 8
SCALAR = ("orders", "buy_lots", "sell_lots")
PER_NODE = ("branch", "activated_at", "triggered_at", "alerts")
SEQUENCES = ("order_times", "order_lots", "notification_nodes")
FIELDS = (*SCALAR, *PER_NODE, *SEQUENCES, "positions", "fills")


def describe_probes():
    return {
        "max_cases": MAX_PROBES,
        "required": ["id", "expect"],
        "steps": "省略則用原行情。只改第一個交易日原有的正式整股成交。每步含 at、price 價格字串，"
        "可選 symbol（預設 DEMO-A）、volume（1～10000 張）。可同時指定不同標的，依時間排列。",
        "expect": "以實例 ID 為鍵。每個實例可指定一項以上的下列確切預期。",
        "counts": list(SCALAR),
        "per_node": list(PER_NODE),
        "orders": "order_times、order_lots 依送出順序。首日用 HH:MM，跨日用 YYYY-MM-DD HH:MM。",
        "notification_nodes": "所有產生通知輸出的節點 ID，順序不限。",
        "positions": "以標的為鍵的期末張數，只核對該實例持有的部位。",
        "fills": "全部逐筆成交的有序陣列，每筆須有 at、symbol、side、lots、price。空陣列表示無成交。",
    }


def _array(value, path, maximum, *, empty=False):
    if not isinstance(value, list) or (not empty and not value) or len(value) > maximum:
        raise ProgramError("ITEM_COUNT", path, f"此欄須為 {0 if empty else 1}～{maximum} 筆陣列。")
    return value


def _mapping(value, path):
    if not isinstance(value, dict) or not value:
        raise ProgramError("EXPECTED_TABLE", path, "請提供至少一項可核對的預期。")
    return value


def _node_fact(card, name):
    if name == "alerts":
        return card in {"priceNotice", "breakoutNotice", "riskNotice"}
    if name == "activated_at":
        return card in {"fullChild", "fillChild", "ocoChild"}
    if name == "branch" and card == "limitBuy":
        return True
    return card in {
        "ocoChild",
        "ocoExit",
        "trailPoints",
        "trailPercent",
        "clockExit",
        "threeExit",
    } or (card in smart_catalog.PORTS and smart_catalog.PORTS[card][1] == smart_catalog.SIGNAL)


def _fields(expected, path, nodes, symbols, times, day):
    result = {}
    table(_mapping(expected, path), path, "", " ".join(FIELDS))
    for name, value in expected.items():
        field = f"{path}.{name}"
        if name in SCALAR:
            result[name] = integer(value, field, 0)
        elif name in SEQUENCES:
            entries = _array(value, field, 64, empty=True)
            if name == "order_times":
                result[name] = [choice(v, field, *times).removeprefix(day + " ") for v in entries]
            elif name == "order_lots":
                result[name] = [integer(v, field) for v in entries]
            else:
                result[name] = sorted(choice(v, field, *nodes) for v in entries)
                if len(entries) != len(set(entries)):
                    raise ProgramError("DUPLICATE_NODE", field, "節點識別不可重複。")
        elif name == "fills":
            result[name] = []
            for i, fill in enumerate(_array(value, field, 64, empty=True)):
                item = f"{field}.{i}"
                table(fill, item, "at symbol side lots price")
                result[name].append(
                    {
                        "at": choice(fill["at"], item + ".at", *times).removeprefix(day + " "),
                        "symbol": choice(fill["symbol"], item + ".symbol", *symbols),
                        "side": choice(fill["side"], item + ".side", "buy", "sell"),
                        "lots": integer(fill["lots"], item + ".lots"),
                        "price": price(fill["price"], item + ".price"),
                    }
                )
        else:
            result[name] = {}
            for key, val in _mapping(value, field).items():
                where = f"{field}.{key}"
                choice(key, where, *(symbols if name == "positions" else nodes))
                if name != "positions" and not _node_fact(nodes[key], name):
                    raise ProgramError("PROBE_NODE", where, "此卡牌不提供要核對的資料。")
                if name in ("positions", "alerts"):
                    integer(val, where, 0)
                elif name in ("activated_at", "triggered_at"):
                    if val is not None:
                        val = choice(val, where, *times).removeprefix(day + " ")
                elif val is not None and (
                    not isinstance(val, str)
                    or not val.strip()
                    or len(val) > 80
                    or not val.isprintable()
                ):
                    raise ProgramError("INVALID_BRANCH", where, "請用分支名稱或 null 表示未選擇。")
                result[name][key] = val
    return result


def _market(data):
    grids = {
        r["symbol"]: set(grid_for(data.date, r["reference"]))
        for r in data.universe
        if r.get("reference")
    }
    slots = {}
    times = set()
    for frame in data.frames:
        at = frame["at"]
        times.add(at)
        if day := frame.get("day"):
            times.add(f"{day} {at}")
        if frame.get("day", data.date) == data.date:
            for tick in ticks(frame):
                slots.setdefault(tick["symbol"], set()).add(at)
    return grids, slots, times


def market_inputs(data):
    """Publish what the current synthetic source can actually accept."""
    grids, slots, times = _market(data)
    return {
        "day": data.date,
        "board": {
            symbol: {
                "times": sorted(moments),
                "min": str(min(grids[symbol])),
                "max": str(max(grids[symbol])),
            }
            for symbol, moments in slots.items()
        },
        "event_times": sorted(times),
    }


def prepare(probes, plan, data):
    """Validate every input before simulating anything. No expressions or callable hooks."""
    members = {m["id"]: {n["id"]: n["card"] for n in m["plan"]["cards"]} for m in plan["members"]}
    symbols = sorted({row["symbol"] for row in data.universe})
    grids, slots, times = _market(data)
    result = {}
    for index, raw in enumerate(_array(probes, "probes", MAX_PROBES)):
        path = f"probes.{index}"
        table(raw, path, "id expect", "steps")
        name = identifier(raw["id"], path + ".id")
        if name in result:
            raise ProgramError("DUPLICATE_PROBE", path + ".id", "測例名稱須唯一。")
        steps = []
        if "steps" in raw:
            seen = set()
            for i, step in enumerate(
                _array(raw["steps"], path + ".steps", sum(map(len, slots.values())))
            ):
                key = f"{path}.steps.{i}"
                table(step, key, "at price", "volume symbol")
                symbol = choice(step.get("symbol", "DEMO-A"), key + ".symbol", *sorted(slots))
                at = choice(step["at"], key + ".at", *sorted(slots[symbol]))
                if (steps and at < steps[-1].at) or (at, symbol) in seen:
                    raise ProgramError(
                        "PROBE_CLOCK", key + ".at", "請按時間排列，同標的同時點只能指定一次。"
                    )
                seen.add((at, symbol))
                value = Decimal(price(step["price"], key + ".price"))
                if value not in grids[symbol]:
                    raise ProgramError(
                        "PROBE_PRICE", key + ".price", f"請用 {symbol} 合成價帶內的合法價位。"
                    )
                volume = (
                    integer(step["volume"], key + ".volume", 1, 10000) if "volume" in step else None
                )
                steps.append(Trade(at, value, volume, symbol))
        expect = {}
        for iid, spec in _mapping(raw["expect"], path + ".expect").items():
            where = f"{path}.expect.{iid}"
            choice(iid, where, *members)
            expect[iid] = _fields(spec, where, members[iid], symbols, sorted(times), data.date)
        result[name] = Case(name, tuple(steps), ()), expect
    return list(result.values())


def assess(state, expect, day):
    """Read all fills from the ledger, including entries beyond the UI's 16-row trace."""
    book = state["ledger"]
    positions, orders = Counter(), defaultdict(list)
    fills = {key: [] for key in expect}
    for account in book["accounts"].values():
        for p in account["positions"]:
            positions[p["instance"], p["symbol"]] += p["lots"]
    for order in book["orders"].values():
        orders[order["instance"]].append(order)
    for item in book["audit"]:
        if item["kind"] != "fill":
            continue
        order = book["orders"][item["order_id"]]
        iid = order["instance"]
        if iid in fills:
            fills[iid].append(
                dict(
                    at=item["at"].removeprefix(day + " "),
                    symbol=order["symbol"],
                    side=order["side"],
                    lots=item["lots"],
                    price=price(item["price"], "ledger.price"),
                )
            )
    checks = []
    for iid, fields in expect.items():
        nodes = state["instances"][iid]["nodes"]
        totals = Counter()
        for fill in fills[iid]:
            totals[fill["side"] + "_lots"] += fill["lots"]
        facts = {
            "orders": len(orders[iid]),
            "buy_lots": totals["buy_lots"],
            "sell_lots": totals["sell_lots"],
            "order_times": [o["at"].removeprefix(day + " ") for o in orders[iid]],
            "order_lots": [o["lots"] for o in orders[iid]],
            "notification_nodes": sorted(
                n for n, v in nodes.items() if "notification" in v["outputs"]
            ),
            "fills": fills[iid],
        }
        for name, wanted in fields.items():
            if name in facts:
                value = facts[name]
            else:
                value = {}
                for key in wanted:
                    if name == "positions":
                        value[key] = positions[iid, key]
                        continue
                    node = nodes[key]
                    trigger = node.get("trigger") or {}
                    value[key] = {
                        "branch": node.get("branch", trigger.get("branch")),
                        "activated_at": node.get("activated_at", node.get("armed", {}).get("at")),
                        "triggered_at": trigger.get("at"),
                        "alerts": len(node.get("alerts", ())),
                    }[name]
            checks.append(
                dict(
                    instance=iid, field=name, expected=wanted, actual=value, passed=wanted == value
                )
            )
    return checks
