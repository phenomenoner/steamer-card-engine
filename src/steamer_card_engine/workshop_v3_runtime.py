"""Deterministic, serializable execution of compiled workshop paper graphs.

This module never connects to a broker. A frame is consumed once and nodes are
visited in compiled dependency order, with accounts owned by the paper ledger.
"""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from copy import deepcopy
from decimal import Decimal
from threading import BoundedSemaphore

from .card_program import ProgramError, digest
from .selection_alert import select_pool
from .workshop_market import WorkshopMarket
from .workshop_ownership import select_positions
from .workshop_plan import number, pool_symbols
from .workshop_replay import timestamp
from . import workshop_v3_ledger as ledger
from . import smart_catalog, smart_replay, superpy_contract, superpy_sim
from .workshop_v3_plan import SHAREABLE as POOLS

ENTRIES = {"touch", "volume", "short"}
TERMINAL = {"done", "skipped", "expired", "unsupported"}
POOL_TIMEOUT_SECONDS = 0.75
_pool_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workshop-selection")
_pool_slots = BoundedSemaphore(2)


def new_simulation(plan, dataset):
    if plan["source"]["id"] != dataset.source or plan["source"]["sourceHash"] != dataset.source_hash:
        raise ValueError("dataset does not match compiled source")
    members = sorted(plan["members"], key=lambda row: row["id"])
    accounts = ledger.create_ledger(plan["profile"]["account_mode"], [m["id"] for m in members], dataset.opening_cash)
    if dataset.source in superpy_contract.SOURCES:
        if plan.get("broker",{}).get("revision")!=superpy_contract.RULES:
            raise ProgramError("SUPERPY_CONTRACT_CHANGED","plan","請重新預檢模擬規格。")
        superpy_sim.attach(accounts, dataset.date, [r["symbol"] for r in dataset.universe])
    return {"schema": "steamer-workshop-simulation/v3", "batch_plan_id": plan["batch_plan_id"],
            "source_hash": dataset.source_hash, "cursor": 0, "frame_count": len(dataset.frames),
            "status": "running", "instances": {m["id"]: {"status": "running", "nodes": {
                n["id"]: {"state": "waiting", "detail": "等待資料。", "outputs": {}}
                for n in m["plan"]["cards"]}} for m in members},
            "ledger": accounts, "share_receipts": [], "diagnostics": [], "subscriptions": [],
            "inventory_seeded": False, "inventory_seed_failed": False, "intraday_symbols": [], "brokerMutations": 0}


def _pool(card, params, dataset, at):
    rows = [row for row in dataset.universe if card != "shortPool" or row.get("eligible")]
    start, end = timestamp(dataset.date, at), timestamp(dataset.date, "13:30")
    observations = [{"symbol": row["symbol"], "fields": {
        key: {"value": str(value), "observed_at": start, "available_at": start, "expires_at": end}
        for key, value in (("price", row.get("reference")), ("volume", row.get("volume")),
                           ("industry", row.get("industry"))) if value is not None}} for row in rows]
    return select_pool({"version": "workshop-v1", "as_of": start, "expires_at": end,
                        "mode": "fixed" if card == "watchlist" else "ranked",
                        "symbols": [row["symbol"] for row in rows][:int(number(params["count"]))] if card == "watchlist" else
                        [row["symbol"] for row in rows], "observations": observations,
                        **({} if card == "volumePool" else {"min_price": params.get("min", "0"),
                                                            "max_price": params.get("max", "1000000000")}),
                        "min_volume": params.get("yVolume", "0"),
                        "industries": [params["industry"]] if "industry" in params else [],
                        "top_n": int(number(params["count"]))})


def _bounded_pool(card, params, dataset, at):
    if not _pool_slots.acquire(blocking=False):
        raise ProgramError("COMPUTE_CAPACITY", "pool", "目前唯讀計算容量已滿。")
    try:
        task = _pool_workers.submit(_pool, card, params, dataset, at)
    except BaseException:
        _pool_slots.release()
        raise
    task.add_done_callback(lambda _: _pool_slots.release())
    try:
        return task.result(timeout=POOL_TIMEOUT_SECONDS)
    except TimeoutError as error:
        raise ProgramError("COMPUTE_TIMEOUT", "pool", "此股池運算逾時，保留其他組合。") from error



def _set(node, state, detail, at, **outputs):
    node.update(state=state, detail=detail, at=at)
    if outputs:
        node["outputs"].update(outputs)
    if state in TERMINAL:
        node["outputs"]["receipt"] = {"state": state, "detail": detail, "at": at}


def _refresh_feeds(state, limit):
    owners = {}
    if state["status"] in ("running", "paused", "needs_reconcile"):
        for iid, instance in state["instances"].items():
            if instance["status"] != "running":
                continue
            for node in instance["nodes"].values():
                for symbol in node["outputs"].get("pool", {}).get("symbols", []):
                    owners.setdefault(symbol, set()).add(iid)
        for order in state["ledger"]["orders"].values():
            if order["remaining_lots"]:
                owners.setdefault(order["symbol"], set()).add(order["instance"])
    state["subscriptions"] = list(owners)[:limit]
    state["subscription_owners"] = {symbol: sorted(owners[symbol]) for symbol in state["subscriptions"]}


def _order(plan, state, instance, node_id, sequence, frame, symbol, side, lots, price, available, *, limit=None):
    order_id = "paper-" + digest([plan.get("execution_nonce", plan["batch_plan_id"]), instance, node_id, sequence, symbol, side])[:24]
    try:
        superpy_sim.submit(state["ledger"], {"id": order_id, "instance": instance, "symbol": symbol,
                                      "side": side, "lots": lots, "price": str(price if limit is None else limit), "at": frame["at"]},tif="IOC")
        filled = min(lots, available)
        if filled:
            superpy_sim.fill(state["ledger"], order_id, "fill-" + order_id, filled, str(price), frame["at"])
        if filled < lots:
            superpy_sim.cancel(state["ledger"], order_id, "cancel-" + order_id, frame["at"])
        return order_id, filled
    except (ProgramError, ValueError) as error:
        if isinstance(error,ProgramError) and "superpy" in state["ledger"]:
            raise
        state["diagnostics"].append({"code": getattr(error, "code", "PAPER_ORDER_REJECTED"),
                                     "instance": instance, "node": node_id, "at": frame["at"], "detail": str(error)})
        return None, 0


def _observe_entry(node, ticks, params, at):
    """Keep one actual tick, never a combination of price and volume from different trades."""
    threshold = number(params["price"])

    def rank(row):
        price = number(row["price"])
        return (price >= threshold, row["lots"] if price >= threshold else price)

    best = node.get("observation")
    for symbol, quote in ticks.items():
        if quote["lots"] > 0 and (not best or rank(quote) > rank(best)):
            best = {"at": at, "symbol": symbol, "price": str(quote["price"]), "lots": quote["lots"]}
            node["observation"] = best


def _evaluate(plan, dataset, state, member, spec, node, inputs, frame, market, accepted, liquidity, cache):
    card, params, iid, nid, at = spec["card"], spec["values"], member["id"], spec["id"], frame["at"]
    seq = state["cursor"] + 1
    if card in smart_catalog.CARDS and card not in POOLS:
        return smart_replay.evaluate(plan, dataset, state, iid, spec, node, inputs, frame, market, accepted, liquidity, _set, _order)
    if card in POOLS:
        if frame["kind"] != "pool":
            return
        if at[:5] >= "13:30":
            _set(node, "expired", "股池資料已過期。", at)
            return
        key = digest([spec["card_version"], params, member["plan"]["scope"], dataset.source_hash,
                      seq, at, list(dataset.universe)])
        shared = plan["profile"]["sharing"]
        if not shared or key not in cache:
            receipt = {"kind": "pool", "key": key, "sequence": seq, "at": at, "consumers": []}
            try:
                receipt["result"] = deepcopy(_bounded_pool(card, params, dataset, at))
            except ProgramError as error:
                receipt["diagnostic"] = error.diagnostic()
            state["share_receipts"].append(receipt)
            if shared:
                cache[key] = receipt
        else:
            receipt = cache[key]
        if "diagnostic" in receipt:
            diagnostic = receipt["diagnostic"]
            receipt["consumers"].append({"instance": iid, "node": nid, "symbols": []})
            state["diagnostics"].append({**diagnostic, "instance": iid, "node": nid, "at": at})
            _set(node, "skipped", diagnostic["message"], at)
            return
        result = deepcopy(receipt["result"])
        selected = []
        for symbol in result["symbols"]:
            if symbol in state["subscriptions"] or len(state["subscriptions"]) < dataset.subscription_limit:
                if symbol not in state["subscriptions"]:
                    state["subscriptions"].append(symbol)
                selected.append(symbol)
        if len(selected) < len(result["symbols"]):
            state["diagnostics"].append({"code": "SUBSCRIPTION_CAPACITY", "instance": iid, "node": nid, "at": at,
                                         "detail": "來源訂閱容量已滿。", "unsubscribed": [
                                             symbol for symbol in result["symbols"] if symbol not in selected]})
        result["symbols"] = selected
        receipt["consumers"].append({"instance": iid, "node": nid, "symbols": selected})
        missing = [row["symbol"] for row in result["excluded"] if row["reason"].startswith("missing_")]
        note = "缺少篩選資料：" + "、".join(missing) + "。" if missing else ""
        _set(node, "done", f"股池選出 {len(selected)} 檔。"+note, at, pool=result)
        return
    if card in ("inventory", "intraday"):
        if state.get("inventory_seed_failed"):
            _set(node, "unsupported", "期初部位未能安全承接，需人工核對。", at)
            return
        if not state["inventory_seeded"] and "positions" not in frame:
            return
        positions = ledger.positions_for(state["ledger"], iid)
        if card == "intraday":
            allowed = set(state["intraday_symbols"])
            positions = [p for p in positions if p["symbol"] in allowed]
        _set(node, "done", f"確認 {len(positions)} 筆部位。", at, positions=positions)
        return
    if card == "journal":
        _set(node, "done", "已記錄上游結果。", at, notification={"upstream": inputs["upstream"], "at": at})
        return
    if card in ("touch", "volume", "imbalance") and not node.get("order_id"):
        try:
            symbols = pool_symbols(inputs["pool"], timestamp(dataset.date, at), nid)
        except ProgramError as error:
            if error.code == "FUTURE_SNAPSHOT":
                return
            _set(node, "expired", error.message, at)
            state["diagnostics"].append({"code": error.code, "instance": iid, "node": nid, "at": at})
            return
        if not symbols:
            _set(node, "skipped", "股池為空。", at)
            state["diagnostics"].append({"code": "EMPTY_POOL", "instance": iid, "node": nid, "at": at})
            return
    if card in ("touch", "volume"):
        if node.get("order_id"):
            oid = node["order_id"]
            order = state["ledger"]["orders"][oid]
            if order["status"] == "canceled":
                _set(node, "skipped", "紙上條件單已撤銷。", at)
                return
            quote = accepted["quotes"].get(order["symbol"])
            available = liquidity.get(order["symbol"], 0)
            if quote and available and number(quote["price"]) <= number(order["price"]):
                filled = min(available, order["remaining_lots"])
                superpy_sim.fill(state["ledger"], oid, "fill-" + digest([oid, seq])[:24], filled, str(quote["price"]), at)
                liquidity[order["symbol"]] -= filled
                order = state["ledger"]["orders"][oid]
            if "superpy" in state["ledger"] and frame["kind"] in ("close","end") and order["remaining_lots"]:
                superpy_sim.cancel(state["ledger"],oid,"expiry-"+oid,at)
                _set(node,"skipped","模擬委託餘量到期撤銷。",at)
                return
            if not order["remaining_lots"]:
                _set(node, "done", f"紙上買進 {order['filled_lots']} 張。", at,
                     intent={"order_id": oid, "filled_lots": order["filled_lots"]})
            else:
                node["detail"] = f"原單在途，已成交 {order['filled_lots']} 張，尚餘 {order['remaining_lots']} 張。"
            return
        ticks = {symbol: accepted["quotes"][symbol] for symbol in symbols if symbol in accepted["quotes"]}
        if not ticks:
            return
        _observe_entry(node, ticks, params, at)
        key = digest(["tick-predicate/v1", spec["card_version"], params, member["plan"]["scope"],
                      dataset.source_hash, seq, at, symbols, ticks])
        shared = plan["profile"]["sharing"]
        if not shared or key not in cache:
            candidates = [symbol for symbol, quote in ticks.items()
                          if quote["lots"] > 0 and number(quote["price"]) >= number(params["price"])
                          and (card != "volume" or quote["lots"] >= int(number(params["quantity"])))]
            receipt = {"kind": "tick_predicate", "key": key, "sequence": seq, "at": at,
                       "result": candidates, "consumers": []}
            state["share_receipts"].append(receipt)
            if shared:
                cache[key] = receipt
        else:
            receipt = cache[key]
        receipt["consumers"].append({"instance": iid, "node": nid})
        for symbol in receipt["result"]:
            quote = accepted["quotes"].get(symbol)
            if not liquidity.get(symbol, 0):
                node["entry_block"] = "條件已達，該筆可用成交量已用完。"
                continue
            oid = "paper-" + digest([plan.get("execution_nonce", plan["batch_plan_id"]), iid, nid, seq, symbol, "buy"])[:24]
            try:
                superpy_sim.submit(state["ledger"], {"id": oid, "instance": iid, "symbol": symbol, "side": "buy",
                                               "lots": int(number(params["lots"])), "price": str(quote["price"]), "at": at})
            except (ProgramError, ValueError) as error:
                if isinstance(error,ProgramError) and "superpy" in state["ledger"]:
                    raise
                state["diagnostics"].append({"code": getattr(error, "code", "PAPER_ORDER_REJECTED"),
                                             "instance": iid, "node": nid, "at": at, "detail": str(error)})
                node["entry_block"] = "條件已達，紙上帳本拒絕委託。請查看診斷。"
                continue
            node["order_id"] = oid
            node.pop("entry_block", None)
            node["trigger"] = {"at": at, "symbol": symbol, "price": str(quote["price"]), "lots": quote["lots"]}
            node["detail"] = "紙上條件單已建立，等待後續成交。"
            return
        return
    if card == "imbalance":
        quotes, books = market.quotes(at), market.books(at)
        eligible = {s: books[s] for s in symbols if s in books and s in quotes and books[s].get("bid") is not None
                    and books[s].get("ask") is not None and books[s].get("bids") and books[s].get("asks")}
        required = (len(symbols) * int(number(params["coverage"])) + 99) // 100
        streak = node.setdefault("streak", {})
        if accepted["reset"] or len(eligible) < required:
            streak.clear()
            node["detail"] = "行情覆蓋不足或已過期。"
            return
        refs = {r["symbol"]: number(r["reference"]) for r in dataset.universe}
        for symbol in list(streak):
            if symbol not in eligible:
                del streak[symbol]
        for symbol, book in sorted(eligible.items()):
            if symbol not in accepted["books"]:
                continue
            bid, ask = sum(book["bids"]), sum(book["asks"])
            imbalance = Decimal(100) * (ask - bid) / (ask + bid) if ask + bid else Decimal(0)
            streak[symbol] = streak.get(symbol, 0) + 1 if number(quotes[symbol]["price"]) > refs[symbol] and imbalance >= number(params["imbalance"]) else 0
            if streak[symbol] >= 3:
                _set(node, "done", f"{symbol} 連續三次假強。", at,
                     signal={"symbol": symbol, "support": str(book.get("support", book["bid"])), "at": at})
                return
        return
    if card == "short":
        signal = inputs["signal"]
        from .workshop_market import _seconds
        if _seconds(at) - _seconds(signal["at"]) > market.max_age_seconds or accepted["reset"]:
            _set(node, "expired", "五檔訊號已過期。", at)
            state["diagnostics"].append({"code": "EXPIRED_SIGNAL", "instance": iid, "node": nid, "at": at})
            return
        symbol = signal["symbol"]
        quote, book = accepted["quotes"].get(symbol), market.books(at).get(symbol)
        bid = (quote or {}).get("bid", (book or {}).get("bid"))
        if not quote or not book or bid is None or number(quote["price"]) >= number(signal["support"]) or number(bid) >= number(signal["support"]):
            return
        lots = int(number(params["lots"]))
        if number(bid) * lots * 1000 > number(params["budget"]):
            _set(node, "skipped", "紙上進場額度不足。", at)
            return
        available = min(liquidity.get(symbol, 0), quote.get("bidLots", book.get("bidLots", 0)))
        if available:
            oid, filled = _order(plan, state, iid, nid, seq, frame, symbol, "short", lots, bid, available)
            liquidity[symbol] -= filled
            if oid:
                _set(node, "done", f"紙上先賣成交 {filled} 張。", at, order={"order_id": oid, "symbol": symbol, "filled_lots": filled})
        return
    if card == "ownership":
        order = inputs["order"]
        positions = [p for p in ledger.positions_for(state["ledger"], iid) if p["symbol"] == order["symbol"] and p["side"] == "short"]
        _set(node, "done", "已核對紙上成交歸屬。", at, positions=positions)
        return
    if card in ("exit", "timed", "cover"):
        positions = ledger.positions_for(state["ledger"], iid)
        allowed = {p["symbol"] for p in inputs["positions"]}
        positions = [p for p in positions if p["symbol"] in allowed and p["side"] == ("short" if card == "cover" else "long")]
        if not positions:
            _set(node, "skipped", "沒有已分配的可處置部位。", at)
            return
        filled_orders = []
        for pos in positions:
            symbol = pos["symbol"]
            quote = accepted["quotes"].get(symbol)
            if not quote or not liquidity.get(symbol, 0):
                continue
            trade, basis = number(quote["price"]), number(pos["basis"])
            gross = basis - trade if card == "cover" else trade - basis
            percent = (gross - (basis + trade) * Decimal(".001")) / basis * 100
            timed = at[:5] >= f"13:{int(number(params.get('minute', '27'))):02}"
            if not timed and (card == "timed" or not (percent >= number(params["profit"]) or percent <= -number(params["stop"]))):
                continue
            oid, filled = _order(plan, state, iid, nid, seq, frame, symbol, "cover" if card == "cover" else "sell", pos["lots"], trade, liquidity[symbol])
            liquidity[symbol] -= filled
            if oid:
                filled_orders.append({"order_id": oid, "filled_lots": filled})
        if filled_orders:
            node["detail"] = f"已紙上處置 {sum(r['filled_lots'] for r in filled_orders)} 張。"
            node.setdefault("orders", []).extend(filled_orders)
            left = ledger.positions_for(state["ledger"], iid)
            if not any(p["symbol"] in allowed and p["side"] == ("short" if card == "cover" else "long") for p in left):
                _set(node, "done", node["detail"], at, intent={"orders": node["orders"]})
        return
    _set(node, "unsupported", f"不支援卡牌 {card}。", at)
    state["diagnostics"].append({"code": "UNSUPPORTED_CARD", "instance": iid, "node": nid, "at": at})


def advance_simulation(plan, dataset, state, limit=1):
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    if state["batch_plan_id"] != plan["batch_plan_id"] or state["source_hash"] != dataset.source_hash:
        raise ValueError("simulation identity mismatch")
    if state["status"] != "running":
        return state
    if "market_view" in state:
        market = WorkshopMarket.restore(state["market_view"])
    else:
        market = WorkshopMarket()
        for frame in dataset.frames[:state["cursor"]]:
            market.feed(frame)
    for _ in range(min(limit, len(dataset.frames) - state["cursor"])):
        frame = dataset.frames[state["cursor"]]
        if dataset.source in superpy_contract.SOURCES:
            frame=superpy_sim.read_frame(state["ledger"],frame)
        if frame.get("day") and frame["day"] != state.get("day"):
            market = WorkshopMarket()
            state["day"] = frame["day"]
        accepted = market.feed(frame)
        if not state["inventory_seeded"] and not state.get("inventory_seed_failed") and "positions" in frame:
            try:
                rows = select_positions(list(frame["positions"]), intraday_only=False)
                intraday = select_positions(rows, intraday_only=True)
                inventory = None
                if state["ledger"]["mode"] == "independent":
                    inventory = {member["id"] for member in plan["members"]
                                 if any(node["card"] in {"inventory", "intraday"} for node in member["plan"]["cards"])}
                ledger.seed_positions(state["ledger"], rows, plan["profile"].get("allocations", []),
                                      inventory_instances=inventory)
                state["intraday_symbols"] = [r["symbol"] for r in intraday]
                state["inventory_seeded"] = True
            except ValueError as error:
                state["inventory_seed_failed"] = True
                state["diagnostics"].append({"code": "INVENTORY_SEED_FAILED", "at": frame["at"], "detail": str(error)})
        liquidity = {s: q["lots"] for s, q in accepted["quotes"].items()}
        cache = {}
        # A hold cannot demote an existing order in the shared account's matching queue.
        # Defer held pools only when they would compete for initial subscription capacity.
        def member_order(member):
            instance = state["instances"][member["id"]]
            deferred = (frame["kind"] == "pool" and instance["status"] == "held"
                        and not any(node.get("order_id") for node in instance["nodes"].values()))
            return deferred, member["id"]

        for member in sorted(plan["members"], key=member_order):
            iid = member["id"]
            inst = state["instances"][iid]
            if inst["status"] not in ("running", "held"):
                continue
            nodes = {n["id"]: n for n in member["plan"]["cards"]}
            wires = member["plan"]["connections"]
            member_liquidity = liquidity if plan["profile"]["account_mode"] == "shared" else liquidity.copy()
            for nid in member["plan"]["order"]:
                node, spec = inst["nodes"][nid], nodes[nid]
                schedule = spec["card"] in smart_catalog.TIMED
                # Journal cards downstream of a multi-day schedule need its final receipt.
                journal = spec["card"] == "journal"
                if frame.get("day", dataset.date) != dataset.date and not (schedule or journal):
                    continue
                if inst["status"] == "held" and spec["card"] not in POOLS and not node.get("order_id"):
                    continue
                if node["state"] in TERMINAL:
                    continue
                inputs, blocked = {}, False
                for wire in wires:
                    if wire["to"]["card"] != nid:
                        continue
                    upstream = inst["nodes"][wire["from"]["card"]]
                    port = wire["from"]["port"]
                    if port not in upstream["outputs"]:
                        if upstream["state"] in TERMINAL:
                            _set(node, "skipped", "相依節點未產生所需輸出。", frame["at"])
                        blocked = True
                        break
                    inputs[wire["to"]["port"]] = upstream["outputs"][port]
                if not blocked:
                    _evaluate(plan, dataset, state, member, spec, node, inputs, frame, market, accepted, member_liquidity, cache)
                if (schedule or journal and "day" in frame) and frame["kind"] == "close":
                    continue
                if frame["kind"] in ("close", "end") and node["state"] == "waiting" and not node.get("order_id"):
                    reason = node.get("entry_block", "錄檔結束前未收到符合條件的事件。")
                    if node.get("uncertain"):
                        reason = "行情中斷，最高價待核對，未建立出場委託。"
                    _set(node, "skipped", reason, frame["at"])
        state["cursor"] += 1
        state["at"] = frame["at"]
    state["market_view"] = market.snapshot()
    if state["cursor"] >= len(dataset.frames):
        state["status"] = ("needs_reconcile" if any(o["remaining_lots"] for o in state["ledger"]["orders"].values())
                           else "completed")
    _refresh_feeds(state, dataset.subscription_limit)
    return state


def control_simulation(plan, dataset, state, action, *, instance=None, order_id=None):
    source_hash = dataset.source_hash if dataset is not None else plan["source"]["sourceHash"]
    if state["batch_plan_id"] != plan["batch_plan_id"] or state["source_hash"] != source_hash:
        raise ValueError("simulation identity mismatch")
    if action == "pause" and state["status"] == "running":
        state["status"] = "paused"
    elif (action == "resume" and state["status"] == "paused") or (action == "reconcile" and state["status"] == "needs_reconcile"):
        outstanding = any(o["remaining_lots"] for o in state["ledger"]["orders"].values())
        if state.get("stop_requested"):
            if not outstanding:
                state["status"] = "stopped"
        elif state["cursor"] < state["frame_count"]:
            state["status"] = "running"
        elif not outstanding:
            state["status"] = "completed"
    elif action == "stop" and state["status"] not in ("completed", "stopped"):
        state["stop_requested"] = True
        state["status"] = ("needs_reconcile" if any(o["remaining_lots"] for o in state["ledger"]["orders"].values())
                           else "stopped")
    elif action in ("hold_instance", "resume_instance"):
        if state["status"] not in ("running", "paused"):
            raise ProgramError("INACTIVE_RUN", "action", "只能調整運行中或時鐘暫停的實例。")
        if instance not in state["instances"]:
            raise ValueError("instance does not belong to this batch")
        target = state["instances"][instance]
        target["status"] = "held" if action == "hold_instance" else "running"
    elif action == "cancel_order":
        if not order_id:
            raise ValueError("order_id is required")
        at = state.get("at") or "paper-control"
        superpy_sim.cancel(state["ledger"], order_id, "control-cancel-" + order_id, at)
        for target in state["instances"].values():
            for node in target["nodes"].values():
                if node.get("order_id") == order_id and node["state"] == "waiting":
                    _set(node, "skipped", "紙上條件單已撤銷。", at)
    elif action not in ("pause", "resume", "reconcile", "stop"):
        raise ValueError("unknown control action")
    limit = dataset.subscription_limit if dataset is not None else plan["source"].get("subscriptionLimit", 1000)
    _refresh_feeds(state, limit)
    return state
