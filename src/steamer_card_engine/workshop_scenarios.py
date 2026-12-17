"""Deterministic falsification cases for the SuperPy synthetic TW board tape.

The strategy stays immutable. Case expectations are derived from typed card inputs,
not by inspecting the decision or order returned by the execution engine.
"""

from dataclasses import replace
from decimal import Decimal

from . import smart_catalog
from .superpy_contract import BASIC, IOC, ROD
from .workshop_entry_cases import moving_average_cases, touch_cases
from .workshop_observation_cases import NOTICES, POOLS, attach_observations, notice_cases, selection
from .workshop_schedule_cases import schedule_cases
from .workshop_signal_cases import GATES, gate_cases
from .workshop_tape import MAX_CASES, Case, Order, Trade, grid_for, ticks

ENTRY = {"watchlist", "priceGate", "limitBuy"}
CHILDREN = ("ocoChild", "fullChild", "fillChild")
TRAILING = ("trailPoints", "trailPercent")
EXITS = ("ocoExit", "threeExit", "clockExit") + TRAILING


def _known_orders(deck):
    cards = {n["card"]: n for n in deck["cards"]}
    if len(cards) != len(deck["cards"]):
        return False
    if any(set(cards) == {"inventory", key} for key in (*EXITS, "exit")):
        return True
    for gate in GATES:
        base = {"watchlist", gate, "limitBuy"}
        linked = gate not in {"spider", "crossSymbol"} and any(
            set(cards) == base | {child} for child in CHILDREN
        )
        if set(cards) == base or linked:
            count = int(cards["watchlist"]["values"]["count"])
            return count >= 2 if gate == "spider" else count == 1
    valid = set(cards) == ENTRY or any(set(cards) == ENTRY | {key} for key in CHILDREN)
    return valid and cards["watchlist"]["values"]["count"] == "1"


def _path(*prices):
    return tuple(Trade(f"09:{i:02d}", price) for i, price in enumerate(prices, 1))


def _bubble(values, day, grid, source):
    """Seeded holdings only. The fixture uses 0.1% each side, not an account tariff."""
    at, later = ("09:03", "09:04") if source == BASIC else ("09:01", "09:02")
    profit, stop = Decimal(values["profit"]), Decimal(values["stop"])

    def band(basis):
        lower = basis * (Decimal("1.001") - stop / 100) / Decimal("0.999")
        upper = basis * (Decimal("1.001") + profit / 100) / Decimal("0.999")
        return lower, upper

    low, high = band(100)
    other_low, other_high = band(70)
    steady_b = next((v for v in grid_for(day, 70) if other_low < v < other_high), None)
    if steady_b is None:
        return [], ["無法使第二檔庫存保持不觸發，未單獨驗證 DEMO-A。"]
    other = Trade(at, steady_b, 1, "DEMO-B")
    cases, gaps = [], []
    steady = next((v for v in grid if low < v < high), None)
    if steady is not None:
        cases.append(Case("bubble_hold", (Trade(at, steady), other), (), fills=()))
    else:
        gaps.append("缺少可讓庫存繼續等待的價位。")
    take = next((v for v in grid if v >= high), None)
    loss = next((v for v in reversed(grid) if v <= low), None)
    for name, tick, label in [("bubble_take", take, "停利"), ("bubble_loss", loss, "停損")]:
        if tick is None:
            gaps.append(f"合成價帶未涵蓋泡泡出場的{label}門檻。")
            continue
        cases.append(
            Case(
                name,
                (Trade(at, tick, 2), other),
                (Order("sell", 2, 2, at),),
                fills=((at, "sell", 2),),
            )
        )
    if take is not None and loss is not None:
        cases.append(
            Case(
                "bubble_partial",
                (Trade(at, take, 1), other, Trade(later, loss, 1)),
                (Order("sell", 2, 1, at), Order("sell", 1, 1, later)),
                fills=((at, "sell", 1), (later, "sell", 1)),
            )
        )
    return cases, gaps


def _trailing(card, values, grid):
    cases, gaps = [], []
    activation = Decimal(values["activation"])
    lots = min(int(values["lots"]), 2)
    if grid[0] < activation:
        cases.append(Case("trail_inactive", _path(grid[0]), (), fills=()))
    else:
        gaps.append("價帶內每筆都已達啟動價。")
    start = next((v for v in grid if v >= activation), None)
    if start is None:
        return cases, gaps + ["啟動價超出合成價帶。"]
    peak = grid[-1]
    if start == peak:
        gaps.append("無法在啟動後再墊高最高價。")
    delta = (
        Decimal(values["gap"]) if card == "trailPoints" else peak * Decimal(values["fall"]) / 100
    )
    exit_price = next((v for v in reversed(grid) if peak - v >= delta), None)
    above = next(v for v in grid if peak - v < delta)
    cases.append(Case("trail_hold", _path(start, peak, above), (), fills=()))
    if exit_price is None:
        return cases, gaps + ["合成價帶內沒有足以觸發回落的價格。"]
    branch = f"從 {peak} 元回落至 {exit_price} 元"
    path = _path(start, peak, above, exit_price)
    cases.append(
        Case(
            "trail_exit",
            path + (Trade("09:05", peak, lots),),
            (Order("sell", lots, lots, "09:04"),),
            branch,
            fills=(("09:05", "sell", lots),),
        )
    )
    if exit_price > grid[0]:
        cases.append(
            Case(
                "trail_missed",
                path + (Trade("09:05", grid[0]),),
                (Order("sell", lots, 0, "09:04"),),
                branch,
                fills=(),
            )
        )
    return cases, gaps


def _inventory(card, values, grid):
    cases, gaps = [], []
    lots = min(int(values["lots"]), 2)
    timed = "minute" in values
    high = low = None
    middle = Decimal("100")
    if card != "clockExit":
        take, loss = Decimal(values["take"]), Decimal(values["loss"])
        middle = next((v for v in grid if loss < v < take), None)
        high = next((v for v in grid if v >= take), None)
        low = next((v for v in reversed(grid) if v <= loss), None)
        if not middle:
            gaps.append("合成價帶沒有兩門檻之間的合法價位。")
        elif not timed:
            cases.append(Case("hold", _path(middle), ()))
        for name, price, branch in (("take", high, "停利"), ("loss", low, "停損")):
            if price is None:
                gaps.append(f"{branch}超出合成價帶。")
            else:
                cases.append(
                    Case(
                        name,
                        _path(price),
                        (Order("sell", lots, lots, "09:01"),),
                        branch,
                        fills=(("09:02", "sell", lots),),
                    )
                )
        if high and low:
            cases.append(
                Case(
                    "reversal",
                    _path(high, low),
                    (Order("sell", lots, 0, "09:01"),),
                    "停利",
                    fills=(),
                )
            )
            if lots > 1:
                path = (Trade("09:01", high), Trade("09:02", high, 1), Trade("09:03", low))
                cases.append(
                    Case(
                        "partial_reversal",
                        path,
                        (Order("sell", lots, 1, "09:01"),),
                        "停利",
                        fills=(("09:02", "sell", 1),),
                    )
                )
    if timed and middle:
        at = f"13:{int(values['minute']):02d}"
        # The 13:21 trade is the final matchable tick. Never assume a later fill.
        filled = lots if at == "13:20" else 0
        orders = (Order("sell", lots, filled, at),)
        fills = (("13:21", "sell", lots),) if filled else ()
        cases.append(Case("clock", _path(middle), orders, "時間", fills=fills))
        if at == "13:20" and middle > grid[0]:
            cases.append(
                Case(
                    "clock_unfilled",
                    (Trade("09:01", middle), Trade("13:21", grid[0])),
                    (Order("sell", lots, 0, at),),
                    "時間",
                    fills=(),
                )
            )
        for name, price, branch in (("clock_take", high, "停利"), ("clock_loss", low, "停損")):
            if price:
                winner = "時間" if values["priority"] == "1" else branch
                cases.append(
                    Case(
                        name,
                        (Trade("09:01", middle), Trade(at, price)),
                        orders,
                        winner,
                        fills=fills,
                    )
                )
    return cases, gaps


def _children(card, values, grid, hit, basis, limit, lots):
    """Split a confirmed parent 1 + N and contrast all-or-nothing and incremental exits."""
    cases, gaps = [], []
    take = Decimal(values["take"])
    trigger = next((v for v in grid if v >= take), None)
    bought = Order("buy", lots, lots, "09:01")
    initial = (Trade("09:01", hit), Trade("09:02", basis, lots))
    if basis < take:
        cases.append(
            Case(
                "wait_child", initial, (bought,), activated="09:02", fills=(("09:02", "buy", lots),)
            )
        )
    elif grid[0] < take:
        cases.append(
            Case(
                "wait_child",
                (initial[0], Trade("09:02", grid[0], lots)),
                (bought,),
                activated="09:02",
                fills=(("09:02", "buy", lots),),
            )
        )
    else:
        gaps.append("子卡閾值過低，合成價帶無法讓成交後的部位繼續等待。")
    if trigger is None:
        return cases, gaps + ["子卡停利價超出合成價帶。"]
    cases.append(
        Case(
            "full_exit",
            initial + (Trade("09:03", trigger, lots),),
            (bought, Order("sell", lots, lots, "09:03")),
            activated="09:02",
            fills=(("09:02", "buy", lots), ("09:03", "sell", lots)),
        )
    )
    if lots == 1:
        return cases, gaps
    if limit >= grid[-1]:
        return cases, gaps + ["所有合成價格都會繼續撮合母單，無法隔離部分成交後的出場。"]
    high = grid[-1]
    first = (initial[0], Trade("09:02", basis, 1), Trade("09:03", high, 1))
    partial = (Order("buy", lots, 1, "09:01"),)
    early = (Order("sell", 1, 1, "09:03"),) if card == "fillChild" else ()
    partial_fills = (("09:02", "buy", 1),) + ((("09:03", "sell", 1),) if early else ())
    cases.append(
        Case(
            "partial_expiry",
            first,
            partial + early,
            activated="09:02" if early else None,
            fills=partial_fills,
        )
    )
    remainder = lots - 1 if early else lots
    path = first + (Trade("09:04", basis, lots - 1), Trade("09:05", high, lots))
    cases.append(
        Case(
            "split_entry",
            path,
            (bought,) + early + (Order("sell", remainder, remainder, "09:05"),),
            activated="09:02" if early else "09:04",
            fills=partial_fills + (("09:04", "buy", lots - 1), ("09:05", "sell", remainder)),
        )
    )
    # Constrain the child IOC to one lot and check its retry uses the unfilled quantity only.
    path = initial + (Trade("09:03", trigger, 1), Trade("09:04", trigger, lots - 1))
    cases.append(
        Case(
            "partial_exit",
            path,
            (bought, Order("sell", lots, 1, "09:03"), Order("sell", lots - 1, lots - 1, "09:04")),
            activated="09:02",
            fills=(("09:02", "buy", lots), ("09:03", "sell", 1), ("09:04", "sell", lots - 1)),
        )
    )
    return cases, gaps


def _order_cases(deck, day, source):
    cards = {n["card"]: n["values"] for n in deck["cards"]}
    grid = grid_for(day)
    if "exit" in cards:
        return _bubble(cards["exit"], day, grid, source)
    for key in GATES:
        if key in cards:
            return gate_cases(key, cards[key], cards["limitBuy"], day)
    for key in EXITS:
        if key in TRAILING and key in cards:
            return _trailing(key, cards[key], grid)
        if key in cards:
            return _inventory(key, cards[key], grid)
    gate = cards["priceGate"]
    entry = cards["limitBuy"]
    threshold, limit = Decimal(gate["price"]), Decimal(entry["limit"])
    below = gate["below"] == "1"
    hits = [v for v in grid if (v <= threshold if below else v >= threshold)]
    misses = [v for v in grid if v not in hits]
    cases, gaps = [], []
    if misses:
        cases.append(Case("no_signal", _path(misses[0] if below else misses[-1]), (), fills=()))
    else:
        gaps.append("價帶內每筆都達標，無法生成未觸發反例。")
    if not hits:
        return cases, gaps + ["觸發價超出 DEMO-A 合成價帶 90～110 元，保留原參數。"]
    hit = hits[-1] if below else hits[0]
    lots = int(entry["lots"])
    if limit < grid[-1]:
        cases.append(
            Case("no_fill", _path(hit, grid[-1]), (Order("buy", lots, 0, "09:01"),), fills=())
        )
    else:
        gaps.append("價帶內沒有高於買進限價的成交，無法驗未成交分支。")
    post, missing = _after_signal(cards, grid, hit, lots, limit)
    return cases + post, gaps + missing


def _after_signal(cards, grid, hit, lots, limit):
    cases, gaps = [], []
    candidates = [v for v in grid if v <= limit]
    if not candidates:
        return cases, gaps + ["限價以下沒有可成交的合成價位。"]
    buy = (Order("buy", lots, lots, "09:01"),)
    for key in ("fullChild", "fillChild"):
        if key in cards:
            extra, missing = _children(key, cards[key], grid, hit, candidates[-1], limit, lots)
            return cases + extra, gaps + missing
    if "ocoChild" not in cards:
        cases.append(
            Case(
                "entry",
                (Trade("09:01", hit), Trade("09:02", candidates[-1], lots)),
                buy,
                fills=(("09:02", "buy", lots),),
            )
        )
        if lots > 1 and limit < grid[-1]:
            cases.append(
                Case(
                    "partial_expiry",
                    (
                        Trade("09:01", hit),
                        Trade("09:02", candidates[-1], 1),
                        Trade("09:03", grid[-1]),
                    ),
                    (Order("buy", lots, 1, "09:01"),),
                    fills=(("09:02", "buy", 1),),
                )
            )
        return cases, gaps
    p = cards["ocoChild"]
    up, down = int(p["takeTicks"]), int(p["lossTicks"])
    # Index the grid independently of the engine's tick walker. Prefer a fill
    # strictly better than the order price to detect use of the wrong basis.
    index = min(len(candidates) - 1, len(grid) - 1 - up)
    if index < down:
        return cases, gaps + ["價帶不足以同時涵蓋成交價與兩側門檻。"]
    if index > down and grid[index] == limit:
        index -= 1
    basis, high, low = grid[index], grid[index + up], grid[index - down]
    armed = (basis, high, low)
    sold = buy + (Order("sell", 1, 1, "09:03"),)
    filled = (("09:02", "buy", 1),)
    cases.append(
        Case(
            "hold",
            _path(hit, basis, grid[index + up - 1], grid[index - down + 1]),
            buy,
            armed=armed,
            fills=filled,
        )
    )
    for name, price, branch in (("take", high, "停利"), ("loss", low, "停損")):
        cases.append(
            Case(
                name,
                _path(hit, basis, price),
                sold,
                branch,
                armed,
                fills=filled + (("09:04", "sell", 1),),
            )
        )
    cases.append(
        Case(
            "reversal",
            _path(hit, basis, high, low),
            buy + (Order("sell", 1, 0, "09:03"),),
            "停利",
            armed,
            fills=filled,
        )
    )
    return cases, gaps


def _with_child(data, graph, cases):
    """Attach exit challenges to the actual trigger, preserving its causal prefix.

    Use one successful signal to exercise the entire exit lifecycle. For each
    other trigger path, verify the entry and first exit outcome. Negative and
    unfilled entries must leave the child dormant.
    """
    specs = {n["card"]: n["values"] for n in graph["cards"]}
    if "priceGate" in specs or not any(k in specs for k in CHILDREN):
        return cases, []
    successful = [c for c in cases if c.orders and c.orders[0].filled]
    result = [c for c in cases if c not in successful]
    if not successful:
        return result, ["母單沒有可成交情境，無法核對子卡。"]
    target = successful[0].target
    ref = next(r["reference"] for r in data.universe if r["symbol"] == target)
    grid = grid_for(data.date, ref)
    limit = Decimal(specs["limitBuy"]["limit"])
    lots = int(specs["limitBuy"]["lots"])
    clock = [
        f["at"]
        for f in data.frames
        if f.get("day", data.date) == data.date and any(r["symbol"] == target for r in ticks(f))
    ]
    gaps = []
    for i, entry in enumerate(successful):
        start = entry.orders[0].at
        prefix = tuple(t for t in entry.trades if t.at <= start)
        hit = next(t.price for t in reversed(prefix) if t.symbol == target)
        # Suffix times are relative to the trigger, not the session open.
        active = clock[clock.index(start) :]
        shift = {f"09:{pos:02d}": at for pos, at in enumerate(active, 1)}
        suffixes, missing = _after_signal(specs, grid, hit, lots, limit)
        if not i:
            gaps.extend(missing)
        for suffix in suffixes[:1] if i else suffixes:
            if (
                any(o.at not in shift for o in suffix.orders)
                or any(t.at not in shift for t in suffix.trades)
                or any(at not in shift for at, _, _ in suffix.fills)
            ):
                gaps.append(f"{entry.name}：訊號出現後，剩餘合成成交不足以驗證 {suffix.name}。")
                continue
            trades = prefix + tuple(
                replace(t, at=shift[t.at], symbol=target) for t in suffix.trades[1:]
            )
            orders = tuple(replace(o, at=shift[o.at]) for o in suffix.orders)
            limits = (limit,) + tuple(
                next(t.price for t in reversed(trades) if t.symbol == target and t.at <= o.at)
                for o in orders[1:]
            )
            result.append(
                replace(
                    suffix,
                    name=entry.name if i else suffix.name,
                    trades=trades,
                    orders=orders,
                    target=target,
                    signal=entry.signal,
                    fills=tuple((shift[t], side, n) for t, side, n in suffix.fills),
                    activated=shift[suffix.activated] if suffix.activated else None,
                    limits=limits,
                )
            )
    return result, gaps


GENERATOR = "steamer-card-scenarios/v2"


def generation(graph):
    """Explain the wiring used to derive the challenge, including repeated cards."""
    nodes = {n["id"]: {"card": n["card"], "inputs": {}} for n in graph["cards"]}
    for wire in graph["connections"]:
        dest = wire["to"]
        nodes[dest["card"]]["inputs"][dest["port"]] = wire["from"]["card"]
    return {"schema": GENERATOR, "max_cases": MAX_CASES, "nodes": nodes}


def _recipe(graph):
    # Follow port bindings from the order writer back to its exact sources.
    # A second writer is only supported when it consumes the first one's fills.
    nodes = {n["id"]: n for n in graph["cards"]}
    bindings = generation(graph)["nodes"]
    primary = [n for n in nodes.values() if n["card"] in (ROD | IOC) and n["card"] not in CHILDREN]
    sinks = [n for n in nodes.values() if n["card"] in NOTICES | {"oddPreview"}]
    if len(primary) > 1:
        return None, "多個獨立委託節點可能競爭同一筆成交。請拆成批次實例，另核對共用帳戶。"
    if len(sinks) > MAX_CASES:
        return None, f"通知或預覽節點超過 {MAX_CASES} 個，請分開驗證。"
    used = set()

    def include(nid):
        if nid not in used:
            used.add(nid)
            for source in bindings[nid]["inputs"].values():
                include(source)

    for writer in primary + [n for n in nodes.values() if n["card"] in CHILDREN]:
        include(writer["id"])
    core = [n for nid, n in nodes.items() if nid in used]
    for sink in sinks:
        include(sink["id"])
    for n in nodes.values():
        if n["card"] in POOLS | {"journal"}:
            used.add(n["id"])
    missing = [nid for nid in nodes if nid not in used]
    if missing:
        return None, "未涵蓋的節點：" + "、".join(missing) + "。請提供相應的自訂測例。"
    if not primary:
        if sinks or any(n["card"] in POOLS for n in nodes.values()):
            return ("observe", []), None
        return None, "此接線缺少可驗證的輸出。"
    writer = primary[0]
    name = writer["card"]
    source = nodes[next(iter(bindings[writer["id"]]["inputs"].values()))]
    if name in smart_catalog.TIMED and source["card"] == "calendarTW":
        return ("schedule", [source, writer]), None
    if name in {"touch", "volume"} and source["card"] in POOLS - {"rollingPool"}:
        return ("touch", [source, writer]), None
    if name == "limitBuy" and source["card"] == "maCross":
        pool = nodes[bindings[source["id"]]["inputs"]["pool"]]
        if pool["card"] in POOLS - {"rollingPool"}:
            return ("average", [pool, source, writer]), None
    # The specialist entry recipes assume a fixed set of watched instruments.
    # A ranked selector can be substituted only after checking its actual input
    # data independently. The executed graph is never rewritten.
    equivalent = [
        {"card": "watchlist", "values": {"count": n["values"]["count"]}}
        if n["card"] in POOLS - {"rollingPool"}
        else n
        for n in core
    ]
    if _known_orders({"cards": equivalent}):
        return ("orders", core), None
    return None, "此委託接線尚無完整自動測例。已保留原行情演練，可在批次加入指定測例。"


def supports_cases(deck):
    return _recipe(deck)[0] is not None


def scenarios(graph, data, *, available=None):
    """Produce expectations before dispatch. Do not identify a recipe by deck ID."""
    recipe, problem = _recipe(graph)
    if problem:
        return [], [problem]
    kind, args = recipe
    if kind == "observe":
        cases, gaps = notice_cases(graph, data)
    elif kind == "schedule":
        cases, gaps = schedule_cases(data, *args)
    elif kind == "touch":
        cases, gaps = touch_cases(data, *args)
    elif kind == "average":
        cases, gaps = moving_average_cases(data, *args)
    else:
        for node in args:
            if node["card"] in POOLS:
                names = selection(data, node)[0][1]
                if names[:1] != ["DEMO-A"] or (
                    any(n["card"] == "spider" for n in args) and "DEMO-B" not in names
                ):
                    return [], [f"{node['id']}：目前排名未選出此觸發條件所需的合成標的。"]
        cases, gaps = _order_cases({"cards": args}, data.date, data.source)
    if kind in ("average", "orders"):
        cases, missing = _with_child(data, graph, cases)
        gaps.extend(missing)
    if not cases:
        return [], gaps or ["合成行情不足以產生反例。"]
    if len(cases) > MAX_CASES:
        gaps.append(f"超過每組 {MAX_CASES} 個自動情境的上限，請分開驗證。")
    return attach_observations(graph, data, cases[:MAX_CASES], gaps, available)
