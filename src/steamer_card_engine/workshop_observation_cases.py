"""Verification of observable outputs on arbitrary connected read-only branches.

Expectations use the proposed synthetic market, never a result returned by a
card, the selector, the scheduler, or the broker simulation.
"""

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal

from .workshop_schedule_cases import calendar_days
from .workshop_tape import MAX_CASES, Case, Trade, grid_for, tape, ticks

POOLS = {"watchlist", "volumePool", "sectorPool", "liquidity", "rollingPool"}
NOTICES = {"priceNotice", "breakoutNotice", "riskNotice"}


def selection(data, node):
    card, p = node["card"], node["values"]
    count = int(p["count"])
    if card == "rollingPool":
        return [(f["at"], f["members"][:count]) for f in data.frames if "members" in f]
    rows = data.universe
    if card != "watchlist":
        rows = sorted(
            (
                r
                for r in rows
                if r["volume"] >= int(p.get("yVolume", 0))
                and Decimal(p.get("min", 0))
                <= Decimal(str(r["reference"]))
                <= Decimal(p.get("max", 1000000000))
                and ("industry" not in p or r.get("industry") == p["industry"])
            ),
            key=lambda r: (-r["volume"], r["symbol"]),
        )
    return [(data.frames[0]["at"], [r["symbol"] for r in rows[:count]])]


def _clock(at):
    h, m = at.split(":")[:2]
    return int(h) * 3600 + int(m) * 60


def _alerts(node, parent, data, available):
    p, key = node["values"], node["card"]
    history, basis = [], {}
    if key == "riskNotice":
        for f in data.frames:
            for r in f.get("InventorySum", []):
                symbol = r["Symbol"]
                if available is not None and not available.get(symbol):
                    continue
                if parent["card"] == "intraday" and r["local"].get("origin") != "confirmed_fill":
                    continue
                if min(r["NETQTY0"], r["SALEQTY0"]) >= 1000:
                    basis[symbol] = Decimal(str(r["AVG_PRICE0"]))
    else:
        history = selection(data, parent)
    # The cooldown belongs to a symbol/reason pair. A suppressed tick does
    # not extend it, and a change of reason may notify immediately.
    next_time, amounts, events = {}, defaultdict(int), []
    for f in data.frames:
        if f.get("day", data.date) != data.date:
            break
        at = f["at"]
        board = {r["symbol"]: r for r in ticks(f)}
        for symbol, r in board.items():
            amounts[symbol] += r["volume"]
        total_updates = {
            r["symbol"] for r in f.get("SWQuote", ()) if r["data_type"] == 3 and r["datetime"] == at
        }
        active = next((symbols for start, symbols in reversed(history) if start <= at), [])
        for symbol in basis if key == "riskNotice" else active:
            reasons = []
            if key == "riskNotice" and f.get("risk"):
                reasons.append(f["risk"])
            if symbol in board:
                price = Decimal(str(board[symbol]["close"]))
                if key == "riskNotice":
                    if (basis[symbol] - price) * 100 >= basis[symbol] * Decimal(p["percent"]):
                        reasons.append("回落")
                elif price >= Decimal(p["price"]) and (
                    key == "priceNotice"
                    or symbol in total_updates
                    and amounts[symbol] >= int(p["volume"])
                ):
                    reasons.append(key)
            for reason in reasons:
                now = _clock(at)
                if now >= next_time.get((symbol, reason), 0):
                    events.append({"at": at, "symbol": symbol, "reason": reason})
                    next_time[symbol, reason] = now + int(p["cooldown"])
    return events


def _preview(data, p):
    odd = next(
        r
        for f in data.frames
        for r in f.get("SWQuote", ())
        if r["exchange"] == "TWSEOdd" and r["data_type"] == 2
    )
    hit = Decimal(str(odd["close"])) >= Decimal(p["price"])
    return {
        "preview_shares": int(p["shares"]) if hit else 0,
        "board_ignored": True,
        "state": "done" if hit else "skipped",
    }


def observe_nodes(nodes, graph):
    """Project actual emitted outputs, including missing deliveries, into bounded facts."""
    parents = {w["to"]["card"]: w["from"]["card"] for w in graph["connections"]}
    facts = {}
    for spec in graph["cards"]:
        nid, card = spec["id"], spec["card"]
        node = nodes[nid]
        out, row = node["outputs"], {}
        if card in POOLS:
            row["pool"] = out.get("pool", {}).get("symbols")
            if card == "rollingPool":
                row["membership"] = node.get("changes", [])
        elif card in NOTICES:
            row["state"] = node["state"]
            row["alerts"] = [
                {k: a.get(k) for k in ("at", "symbol", "reason")}
                for a in out.get("notification", ())
            ]
        elif card == "oddPreview":
            notice = out.get("notification", {})
            preview = [
                x.get("shares")
                for x in notice.get("paper_intents", [])
                if x.get("paper_intent") == "preview"
            ]
            row["preview_shares"] = preview[0] if len(preview) == 1 else 0 if not preview else None
            row["board_ignored"] = any(
                r["id"] == "board"
                and not r["valid"]
                and not r["signal"]
                and r["reason"] == "different_stream"
                for r in notice.get("observations", [])
            )
            row["state"] = node["state"]
        elif card == "calendarTW":
            row["calendar"] = out.get("calendar")
        elif card == "journal":
            parent = parents[nid]
            upstream = nodes[parent]["outputs"].get("receipt")
            notice = out.get("notification", {})
            row["journal_from"] = (
                parent
                if upstream
                and notice.get("upstream") == upstream
                and notice.get("at") == upstream.get("at")
                else None
            )
        if row:
            facts[nid] = row
    return facts


def attach_observations(graph, data, cases, gaps, available=None):
    nodes = {n["id"]: n for n in graph["cards"]}
    upstream = {w["to"]["card"]: nodes[w["from"]["card"]] for w in graph["connections"]}
    enriched = []
    for case in cases:
        market = tape(data, case)
        facts = {}
        for nid, n in nodes.items():
            card = n["card"]
            if card in POOLS:
                history = selection(market, n)
                facts[nid] = {"pool": history[-1][1]}
                if card == "rollingPool":
                    facts[nid]["membership"] = [{"at": at, "symbols": s} for at, s in history]
            elif card in NOTICES:
                alerts = _alerts(n, upstream[nid], market, available)
                facts[nid] = {"alerts": alerts, "state": "done" if alerts else "skipped"}
            elif card == "calendarTW":
                facts[nid] = {"calendar": calendar_days(market, int(n["values"]["days"]))}
            elif card == "journal":
                facts[nid] = {"journal_from": upstream[nid]["id"]}
            elif card == "oddPreview":
                facts[nid] = _preview(market, n["values"])
        enriched.append(replace(case, observations=facts))
    for nid, n in nodes.items():
        wanted = [c.observations.get(nid, {}) for c in enriched]
        if n["card"] in NOTICES:
            reason = "回落" if n["card"] == "riskNotice" else n["card"]
            reached = [any(x["reason"] == reason for x in w["alerts"]) for w in wanted]
            if not any(reached):
                gaps.append(f"{nid}：目前股池、部位或價帶未涵蓋此通知的觸發情境。")
        if n["card"] == "oddPreview" and len({v["state"] for v in wanted}) < 2:
            gaps.append(f"{nid}：零股門檻在合成價帶內無法同時測達標與未達標。")
    return enriched, gaps


def notice_cases(graph, data):
    """Build positive, negative, boundary and selection disturbances for all observers."""
    results = {}
    observed = [n for n in graph["cards"] if n["card"] in NOTICES | {"oddPreview"}]
    grids = {r["symbol"]: grid_for(data.date, r["reference"]) for r in data.universe}
    securities = {r["symbol"] for f in data.frames for r in ticks(f)}
    first = next(f["at"] for f in data.frames if ticks(f))
    gaps = []

    def add(name, steps, volumes=()):
        case = Case(name, tuple(steps), (), fills=(), previous_volume=volumes)
        if case.path in results:
            return
        if len(results) >= MAX_CASES:
            if not gaps:
                gaps.append(f"此組合的通知路徑超過 {MAX_CASES} 組，請分開驗證或加入指定測例。")
            return
        results[case.path] = replace(
            case,
            name=name + "-" + str(len(results) + 1)
            if any(c.name == name for c in results.values())
            else name,
        )

    for spec in observed:
        kind, p = spec["card"], spec["values"]
        if kind == "oddPreview":
            grid, target = grids["DEMO-A"], Decimal(p["price"])
            low = next((v for v in reversed(grid) if v < target), grid[0])
            high = next((v for v in grid if v >= target), grid[-1])
            add("odd_board_only", [Trade(first, high), Trade("09:30", low, odd=True)])
            add("odd_preview", [Trade(first, low), Trade("09:30", high, odd=True)])
            continue
        high, low, below = [], [], []
        risk = kind == "riskNotice"
        quantity = int(p.get("volume", 1))
        for symbol in sorted(securities):
            grid = grids[symbol]
            if risk:
                ref = next(
                    Decimal(str(r["reference"])) for r in data.universe if r["symbol"] == symbol
                )
                boundary = ref * (1 - Decimal(p["percent"]) / 100)
                hit = next((v for v in reversed(grid) if v <= boundary), grid[0])
                miss = next((v for v in grid if v > boundary), grid[-1])
            else:
                boundary = Decimal(p["price"])
                hit = next((v for v in grid if v >= boundary), grid[-1])
                miss = next((v for v in reversed(grid) if v < boundary), grid[0])
            high.append(Trade(first, hit, quantity, symbol))
            low.append(Trade(first, miss, quantity, symbol))
            below.append(Trade(first, hit, max(1, quantity - 1), symbol))
        add("risk_events" if risk else "alert_below", low)
        add("risk_drawdown" if risk else "alert_cooldown", high)
        if quantity > 1:
            add("alert_cumulative", below + [replace(s, at="09:02", volume=1) for s in high])
            add("alert_price_only", below + [replace(s, at="09:02", volume=1) for s in low])
        if any(n["card"] in {"volumePool", "sectorPool", "liquidity"} for n in graph["cards"]):
            add("pool_ranking", high, (("DEMO-C", 4200), ("DEMO-B", 4200)))
        if any(n["card"] == "rollingPool" for n in graph["cards"]):
            add("pool_rotation", low + [replace(s, at="09:06") for s in high])
    if not observed:
        add("pool_snapshot", [])
        add("pool_ranking", [], (("DEMO-C", 4200), ("DEMO-B", 4200)))
    return list(results.values()), gaps
