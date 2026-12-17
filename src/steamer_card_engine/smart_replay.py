"""Causal, local-only evaluations for the TW example tape and paper ledger."""

from collections import Counter

from . import smart_catalog as catalog
from . import superpy_sim as ledger
from datetime import datetime
from .card_program import digest
from .feature_cards import condition_card, moving_average_card, odd_lot_card
from .taiwan_market import BOARD_LOT, INTRADAY_ODD_LOT, move_stock_ticks
from .timed_cards import TimedCards
from .workshop_market import _seconds
from .workshop_plan import number
from .workshop_replay import Dataset
from .workshop_sources import synthetic

A, B, C = "DEMO-A", "DEMO-B", "DEMO-C"
DAYS = ("2026-12-09", "2026-12-10", "2026-12-14")


def stamp(day, at):
    return datetime.fromisoformat(day+"T"+at).isoformat()+"+08:00"


def dataset():
    base = synthetic()
    universe = tuple({**row, "industry": str(1 + i % 2), "eligible": True} for i, row in enumerate(base.universe))
    frames = [
        {"kind": "pool", "at": "08:45", "day": DAYS[0], "members": [A, B]},
        {"kind": "open", "at": "09:00", "day": DAYS[0], "positions": base.frames[1]["positions"]},
    ]
    total = 0
    for minute, (price, lots) in enumerate(
        [
            (100, 2),
            (99, 3),
            (98, 2),
            (103, 2),
            (103, 1),
            (105, 2),
            (104, 3),
            (106, 4),
            (102, 4),
            (95, 4),
            (104, 3),
            (104, 3),
        ],
        1,
    ):
        total += lots
        at = f"09:{minute:02}"
        quotes = {
            A: dict(price=price, lots=lots, total=total, total_at=at),
            B: dict(price=70 if minute < 4 else 71, lots=3, total=minute * 3, total_at=at),
            C: dict(price=61, lots=4, total=minute * 4, total_at=at),
        }
        frames.append(
            dict(
                day=DAYS[0],
                kind="trade",
                at=at,
                quotes=quotes,
                closed=True,
                **({"members": [B, C]} if minute == 6 else {}),
            )
        )
    frames.extend(
        [
            dict(day=DAYS[0], kind="risk", at="09:13", risk="失聯"),
            dict(day=DAYS[0], kind="risk", at="09:14", risk="失聯"),
            dict(day=DAYS[0], kind="risk", at="09:15", risk="待核對"),
            dict(day=DAYS[0], kind="odd", at="09:30", odd_price=103),
            dict(day=DAYS[0], kind="trade", at="13:20", quotes={A: dict(price=104, lots=4)}),
            dict(day=DAYS[0], kind="trade", at="13:21", quotes={A: dict(price=105, lots=4)}),
            dict(day=DAYS[0], kind="close", at="13:30"),
        ]
    )
    # Subsequent days contain schedule observations only. A closed day tests the calendar filter.
    for day in (DAYS[1], "2026-12-12", DAYS[2]):
        frames.append(dict(day=day, at="09:04", kind="schedule", quotes={A: dict(price=102, lots=2)}))
    frames.append(dict(day=DAYS[-1], at="13:30", kind="end"))
    return Dataset(
        catalog.SOURCE,
        catalog.SOURCE_TITLE,
        "synthetic",
        digest([universe, frames, DAYS]),
        DAYS[0],
        universe,
        tuple(frames),
        dict(Counter(f["kind"] for f in frames)),
        "首日逐筆，後續只演練長效排程。零股僅作獨立預覽。",
    )


def _spider(node, p, frame, market, refs):
    at, day = frame["at"], frame["day"]
    quotes = market.quotes(at)
    readings = {}
    groups = []
    for symbol, thresholds in [
        (A, {"price": p["price"], "total": p["volume"], "pct": p["percent"], "minute": p["entryMinute"]}),
        (B, {"price": p["second"], "pct": p["secondPct"], "regular": "1", "fresh": "1"}),
    ]:
        q = quotes.get(symbol)
        children = []
        for name, threshold in thresholds.items():
            key = symbol + "." + name
            children.append({"op": "gte", "observation": key, "stream": symbol, "threshold": threshold})
            if not q or not q["lots"] or not refs.get(symbol):
                continue
            values = {
                "price": q["price"],
                "total": q.get("total"),
                "pct": (number(q["price"]) / number(refs[symbol]) - 1) * 100,
                "minute": int(_seconds(at) // 60) - 540,
                "regular": int(not frame.get("trial")),
                "fresh": 1,
            }
            if values[name] is None:
                continue
            seen = q.get("total_at") if name == "total" else node["seen"].get(symbol)
            if not seen:
                continue
            readings[key] = {
                "stream": symbol,
                "observed_at": stamp(day, seen),
                "available_at": stamp(day, seen),
                "value": str(values[name]),
            }
        groups.append({"op": "and", "children": children})
    result = condition_card(
        dict(
            at=stamp(day, at),
            max_nodes=11,
            max_depth=3,
            max_age_seconds=int(p["age"]),
            observations=readings,
            expression=dict(op="and", children=groups),
            paper_resource_available=True,
        )
    )
    node["checks"] = [
        {
            "key": row["observation"],
            "passed": row["value"],
            "reason": row["reason"],
            **readings.get(row["observation"], {}),
        }
        for row in result["observations"]
    ]
    return result["signal"] == "triggered"


def _condition(card, node, p, frame, market, quotes, symbols, refs):
    at, day = frame["at"], frame["day"]
    if card == "spider":
        node.setdefault("seen", {}).update({k: at for k in quotes})
        if {A, B} <= set(symbols) and (A in quotes or B in quotes) and _spider(node, p, frame, market, refs):
            return A, C, "A 與 B 八條件全數成立"
        return
    for symbol in symbols:
        q = quotes.get(symbol)
        if not q or not q["lots"]:
            continue
        price, total = number(q["price"]), q.get("total")
        threshold = number(p.get("price", 0))
        met = price >= threshold
        down = p.get("below") == "1"
        enough = total is not None and total >= int(p.get("volume", 0))
        node["last"] = dict(symbol=symbol, at=at, price=str(price), total=total)
        node["detail"] = f"{symbol} {at} 成交 {price} 元，條件尚未成立。"
        if card == "priceGate" and (price <= threshold if down else met):
            return symbol, symbol, "價格達標"
        if card == "totalGate" and enough:
            return symbol, symbol, f"當日累計 {total} 張"
        if card == "changeGate":
            if not refs.get(symbol):
                node["detail"] = "缺少有效參考價。"
                continue
            pct = (price / number(refs[symbol]) - 1) * 100
            if (-pct if down else pct) >= number(p["percent"]):
                return symbol, symbol, f"相對參考價變動 {pct:.2f}%"
        if card == "alternative" and ((met and enough) or price <= number(p["loss"])):
            return symbol, symbol, "價量突破" if met else "回落達標"
        if card in ("anyGate", "allGate"):
            fresh = q.get("total_at") and 0 <= _seconds(at) - _seconds(q["total_at"]) <= int(p["age"])
            volume_ok = fresh and enough
            node["checks"] = {"price": met, "volume": bool(volume_ok), "fresh": bool(fresh)}
            if (met and volume_ok) if card == "allGate" else (met or volume_ok):
                return symbol, symbol, "價格與累計量" if met and volume_ok else "價格" if met else "累計量"
        if card == "crossSymbol" and symbol == A and met:
            return A, B, "A 觸價"
        if card == "maCross" and frame.get("closed"):
            bars = node.setdefault("bars", {}).setdefault(symbol, [])
            end = stamp(day, at)
            bars.append(dict(end_at=end, available_at=end, closed=True, close=str(price)))
            result = moving_average_card(
                dict(
                    at=end,
                    bars=bars,
                    period=int(p["period"]),
                    direction="down" if down else "up",
                    interval_seconds=60,
                    max_age_seconds=60,
                )
            )
            node["average"] = result
            if result["signal"] == "triggered":
                return symbol, symbol, "收線下穿均線" if down else "收線上穿均線"
            if result["reason"] == "insufficient_warmup":
                node["detail"] = "等待足夠的已收線一分 K。"


def _schedule(node, card, p, frame, calendar, quotes, submit):
    day, at = frame["day"], frame["at"]
    case = catalog.TIMED[card][0]
    if frame["kind"] in ("close", "end") or not quotes.get(A, {}).get("lots"):
        return
    if case <= 17 and at[:5] != "09:04":
        return
    if case >= 18 and day != DAYS[0]:
        return
    config = dict(
        case=f"TW-C{case}",
        target=int(p["target"]),
        daily_cap=int(p["daily"]),
        trade_dates=calendar,
        batch=int(p.get("batch", p["target"])),
    )
    if case >= 18:
        config["slots"] = [f"09:{int(p['start']) + i * int(p['interval']):02}:00" for i in range(int(p["parts"]))]
    model = TimedCards(config, node.get("timing"))
    size = len(model.state["actions"])
    # One scheduling event per minute, even if several ticks arrive during the slot.
    when = stamp(day, at[:5])
    if node.get("last_slot")==when:
        return
    if case <= 16 and number(quotes[A]["price"]) < number(p.get("price",0)):
        return
    node["last_slot"]=when
    model.apply(
        dict(id=when, at=when, kind="tick", trigger=number(quotes[A]["price"]) >= number(p.get("price", 0)))
    )
    if len(model.state["actions"]) > size:
        action = model.state["actions"][-1]
        lots = action["lots"]
        filled = submit(lots)
        model.apply(
            dict(
                id=when + "-report",
                at=when,
                kind="report",
                order_id=action["order_id"],
                status="filled" if filled == lots else "canceled",
                fill=filled,
            )
        )
        node.setdefault("schedule", []).append({"day": day, "at": at, "lots": lots, "filled": filled})
        node["detail"] = f"已排程 {size + 1} 筆，累計成交 {model.state['filled']} 張，目標 {p['target']} 張。"
    node["timing"] = model.snapshot()


def _arm_oco(node, parent, book, params, day, seq):
    """Bind the child to one confirmed fill, never to seeded or pooled inventory."""
    if "armed" in node:
        return node["armed"]
    if parent["side"] != "buy" or parent["lots"] != 1 or parent["filled_lots"] != 1:
        node["detail"] = "等待母單一張確認成交。"
        return None
    fills = [r for r in book["audit"] if r["kind"] == "fill" and r["order_id"] == parent["id"]]
    if len(fills) != 1 or fills[0]["lots"] != 1:
        raise ValueError("unmatched parent fill")
    price = number(fills[0]["price"])
    date = datetime.fromisoformat(day).date()
    node["armed"] = {
        "parent_id": parent["id"], "symbol": parent["symbol"], "basis": str(price),
        "take": str(move_stock_ticks(price, int(params["takeTicks"]), "TWSE", date)),
        "loss": str(move_stock_ticks(price, -int(params["lossTicks"]), "TWSE", date)),
        "seq": seq, "at": fills[0]["at"],
    }
    node["detail"] = f"母單成交 {price} 元，停利 {node['armed']['take']} 元、停損 {node['armed']['loss']} 元。"
    return node["armed"]


def _exit(node, card, p, frame, price, reset):
    if card in ("trailPoints", "trailPercent"):
        if reset and "high" in node:
            node["uncertain"] = True
        if node.get("uncertain"):
            node["detail"] = "行情中斷，最高價待核對。"
            return
        if price < number(p["activation"]) and "high" not in node:
            return
        high = max(price, number(node.get("high", 0)))
        node["high"] = str(high)
        line = high - number(p["gap"]) if card == "trailPoints" else high * (1 - number(p["fall"]) / 100)
        node["detail"] = f"最高 {high} 元，回落至 {line} 元出場。"
        if price <= line:
            return f"從 {high} 元回落至 {price} 元"
        return
    timed = "minute" in p and f"13:{int(p['minute']):02}" <= frame["at"] < "13:30"
    if timed and p.get("priority") == "1":
        return "時間"
    if "take" in p and price >= number(p["take"]):
        return "停利"
    if "loss" in p and price <= number(p["loss"]):
        return "停損"
    if timed:
        return "時間"


def _alert(node, p, symbol, reason, at, detail):
    key = symbol + "/" + reason
    sent = node.setdefault("sent", {})
    if key in sent and _seconds(at) - _seconds(sent[key]) < int(p["cooldown"]):
        return
    sent[key] = at
    node.setdefault("alerts", []).append(dict(symbol=symbol, reason=reason, at=at, detail=detail))
    node["detail"] = f"本機通知 {len(node['alerts'])} 筆，最近一筆 {at} {symbol} {detail}。"


def _odd(day, frame, p):
    base = dict(venue="TWSE", session=INTRADAY_ODD_LOT, symbol=A)
    event = dict(**base, kind="normal", at=stamp(day, frame["at"]), price=str(frame["odd_price"]), shares=10)
    fixture = dict(
        schema="steamer-odd-lot/v1",
        origin="synthetic",
        trade_dates=[day],
        stream=base,
        events=[
            {**event, "id": "board", "session": BOARD_LOT},
            {**event, "id": "odd"},
            {**event, "id": "preview", "kind": "order", "shares": int(p["shares"]), "side": "buy"},
        ],
    )
    return odd_lot_card(dict(fixture=fixture, threshold=p["price"]))


def evaluate(plan, data, state, iid, spec, node, inputs, frame, market, accepted, liquidity, finish, instant):
    """Consume this frame only. Orders, receipts and cash remain in the batch's existing ledger."""
    card, p, nid = spec["card"], spec["values"], spec["id"]
    at, day, seq = frame["at"], frame["day"], state["cursor"] + 1
    quotes = accepted["quotes"]
    closing = frame["kind"] in ("close", "end")
    book = state["ledger"]
    refs = {r["symbol"]: r.get("reference") for r in data.universe}
    symbols = inputs.get("pool", {}).get("symbols", [])

    def submit(symbol, side, lots, limit=None):
        tick = quotes[symbol]
        no_match = limit is not None and number(tick["price"]) > number(limit)
        oid, filled = instant(
            plan,
            state,
            iid,
            nid,
            seq,
            {**frame, "at": day + " " + at},
            symbol,
            side,
            lots,
            tick["price"],
            0 if no_match else liquidity.get(symbol, 0),
            limit=limit,
        )
        liquidity[symbol] -= filled
        if oid:
            node.setdefault("orders", []).append({"order_id": oid, "filled_lots": filled})
        return filled

    if card == "calendarTW":
        finish(node, "done", f"有效期 {p['days']} 個合成交易日。", at, calendar=list(DAYS[: int(p["days"])]))
    elif card in catalog.TIMED:
        if frame["kind"] == "end":
            finish(
                node,
                "done",
                node["detail"] if node.get("schedule") else "有效期內沒有排程。",
                at,
                **({"intent": {"orders": node["orders"]}} if node.get("orders") else {}),
            )
        else:
            _schedule(
                node,
                card,
                p,
                frame,
                inputs["calendar"],
                quotes,
                lambda lots: submit(A, "buy", lots, p.get("limit")),
            )
    elif card == "rollingPool":
        if "members" in frame:
            members = frame["members"][: int(p["count"])]
            history = node.setdefault("changes", [])
            history.append(dict(at=at, symbols=members))
            node["outputs"]["pool"] = dict(
                symbols=members,
                version="rolling-" + str(seq),
                as_of=stamp(day, at),
                expires_at=stamp(day, "13:30"),
            )
            node["detail"] = " → ".join(r["at"] + " " + "/".join(r["symbols"]) for r in history)
        if closing:
            finish(node, "done", node["detail"], at)
    elif card == "oddPreview" and "odd_price" in frame:
        result = _odd(day, frame, p)
        triggered = any(r["paper_intent"] == "preview" for r in result["paper_intents"])
        finish(
            node,
            "done" if triggered else "skipped",
            f"零股觸價，僅預覽 {p['shares']} 股。" if triggered else "零股未達門檻或不符預覽資格。",
            at,
            notification=result,
        )
    elif card in {"priceNotice", "breakoutNotice", "riskNotice"}:
        if card == "riskNotice":
            for pos in inputs["positions"]:
                symbol = pos["symbol"]
                if frame.get("risk"):
                    _alert(node, p, symbol, frame["risk"], at, frame["risk"])
                q = quotes.get(symbol)
                if (
                    q
                    and q["lots"]
                    and number(q["price"]) <= number(pos["basis"]) * (1 - number(p["percent"]) / 100)
                ):
                    _alert(node, p, symbol, "回落", at, f"持倉回落至 {q['price']} 元")
        else:
            for symbol in symbols:
                q = quotes.get(symbol)
                if (
                    q
                    and q["lots"]
                    and number(q["price"]) >= number(p["price"])
                    and ("volume" not in p or (q.get("total_at") == at and q.get("total", 0) >= int(p["volume"])))
                ):
                    _alert(node, p, symbol, card, at, f"成交 {q['price']} 元")
        if closing:
            if node.get("alerts"):
                finish(node, "done", node["detail"], at, notification=node["alerts"])
            else:
                finish(node, "skipped", "沒有符合條件的通知。", at)
    elif card in {"fullChild", "fillChild"}:
        parent = book["orders"][inputs["order"]["order_id"]]
        confirmed = parent["filled_lots"]
        room = confirmed - node.get("sold", 0)
        full = confirmed == parent["lots"]
        if card == "fullChild" and not full:
            node["detail"] = f"母單已成 {confirmed}／{parent['lots']} 張，等待滿額。"
            if closing or parent["status"] == "canceled":
                finish(node, "skipped", f"母單未滿額，請核對已成交的 {confirmed} 張。", at)
            return
        symbol = parent["symbol"]
        if room > 0:
            node.setdefault("activated_at", at)
            node["detail"] = f"母單累計成交 {confirmed} 張，子卡可處理 {room} 張。"
            if symbol in quotes and number(quotes[symbol]["price"]) >= number(p["take"]) and liquidity.get(symbol):
                node["sold"] = node.get("sold", 0) + submit(symbol, "sell", room)
        if not parent["remaining_lots"] and confirmed and node.get("sold") == confirmed:
            finish(node, "done", f"依母單成交反向處理 {confirmed} 張。", at, intent={"orders": node["orders"]})
        elif closing:
            finish(node, "skipped", f"母單已成 {confirmed} 張，子卡已處理 {node.get('sold', 0)} 張。", at)
    elif catalog.PORTS[card][1] == catalog.SIGNAL:
        match = _condition(card, node, p, frame, market, quotes, symbols, refs)
        if match:
            observed, target, branch = match
            q = market.quotes(at)[observed]
            node["trigger"] = dict(at=at, symbol=observed, price=str(q["price"]), lots=q["lots"], branch=branch)
            finish(node, "done", f"{branch}，目標 {target}。", at, signal=dict(symbol=target, at=at, seq=seq))
    elif card == "limitBuy" or card in {"ocoChild", "ocoExit", "trailPoints", "trailPercent", "clockExit", "threeExit"}:
        if node.get("order_id"):
            oid = node["order_id"]
            order = book["orders"][oid]
            symbol, side = order["symbol"], order["side"]
            q = quotes.get(symbol)
            if q and order["remaining_lots"] and liquidity.get(symbol, 0):
                price, limit = number(q["price"]), number(order["price"])
                if price <= limit if side == "buy" else price >= limit:
                    amount = min(liquidity[symbol], order["remaining_lots"])
                    ledger.fill(book, oid, "fill-" + digest([oid, seq])[:24], amount, str(price), at)
                    liquidity[symbol] -= amount
            if closing and order["remaining_lots"]:
                ledger.cancel(book, oid, "expiry-" + oid, at)
            node["detail"] = (
                f"{node['branch']}，已成交 {order['filled_lots']} 張，在途 {order['remaining_lots']} 張。"
            )
            if not order["remaining_lots"]:
                canceled = order["status"] == "canceled"
                finish(
                    node,
                    "skipped" if canceled else "done",
                    node["detail"] + ("餘量到期撤銷。" if canceled else ""),
                    at,
                    **({"intent": {"order_id": oid}} if side == "sell" else {}),
                )
            return
        if card == "limitBuy":
            signal = inputs["signal"]
            side, symbol, lots, limit, branch = "buy", signal["symbol"], int(p["lots"]), p["limit"], "限價買進"
            # A different symbol may have just traded on an earlier callback.
            # Only use it to validate the target. Fills require a subsequent event.
            target_quotes = market.quotes(at) if "superpy" in book else quotes
            if (
                signal["seq"] != seq
                or not refs.get(symbol)
                or not target_quotes.get(symbol, {}).get("lots")
                or not any(r["symbol"] == symbol and r.get("eligible") for r in data.universe)
            ):
                finish(node, "skipped", f"{symbol} 缺有效合約或有效期內的成交，保留觸發紀錄。", at)
                return
        elif card == "ocoChild":
            parent = book["orders"][inputs["order"]["order_id"]]
            levels = _arm_oco(node, parent, book, p, day, seq)
            if levels is None or seq <= levels["seq"]:
                return
            symbol = levels["symbol"]
            if not quotes.get(symbol, {}).get("lots"):
                return
            price = number(quotes[symbol]["price"])
            branch = _exit(node, card, levels, frame, price, False)
            if not branch:
                return
            side, lots, limit = "sell", 1, str(price)
        else:
            if accepted["reset"] and "high" in node:
                node["uncertain"] = True
            if not quotes.get(A, {}).get("lots"):
                return
            price = number(quotes[A]["price"])
            branch = _exit(node, card, p, frame, price, accepted["reset"])
            if not branch:
                return
            available = sum(r["lots"] for r in inputs["positions"] if r["symbol"] == A and r["side"] == "long")
            side, symbol, lots, limit = "sell", A, min(available, int(p["lots"])), str(price)
            if not lots:
                finish(node, "skipped", "缺少已分配的 DEMO-A 部位。", at)
                return
        oid = (
            "paper-"
            + digest([plan.get("execution_nonce", plan["batch_plan_id"]), iid, nid, seq, symbol, side])[:24]
        )
        try:
            ledger.submit(
                book, dict(id=oid, instance=iid, symbol=symbol, side=side, lots=lots, price=limit, at=at)
            )
        except ValueError as error:
            state["diagnostics"].append(
                dict(instance=iid, node=nid, code="PAPER_ORDER_REJECTED", detail=str(error), at=at)
            )
            finish(node, "skipped", f"{branch}已命中，紙上資金或部位不足。", at)
            return
        node.update(order_id=oid, branch=branch, detail=f"{at} {branch}，委託 {symbol} {lots} 張，等待後續成交。")
        if side == "buy":
            node["outputs"]["order"] = {"order_id": oid}
        else:
            node["trigger"] = dict(at=at, symbol=symbol, price=limit, lots=quotes[symbol]["lots"], branch=branch)
