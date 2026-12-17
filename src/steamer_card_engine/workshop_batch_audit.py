"""Independent, read-only checks on a simulated SuperPy batch and its wire receipts."""

from collections import Counter
from decimal import Decimal

from . import superpy_contract, superpy_sim
from .workshop_tape import ticks
from .workshop_ownership import select_positions


def source_positions(data):
    raw = next((frame["InventorySum"] for frame in data.frames if "InventorySum" in frame), [])
    inventory = select_positions(superpy_sim.inventory(raw), intraday_only=False)
    expected = Counter()
    for row in inventory:
        expected[row["symbol"]] += row["lots"]
    return expected


def opening_positions(plan, data):
    """Compute expected allocations from the source, not the final strategy ledger."""
    expected = source_positions(data)
    initial = Counter()
    if plan["profile"]["account_mode"] == "shared":
        for allocation in plan["profile"]["allocations"]:
            symbol, lots = allocation["symbol"], allocation["lots"]
            initial[allocation["instance"], symbol] = lots
            expected[symbol] -= lots
        for symbol, lots in expected.items():
            initial[None, symbol] = lots
    else:
        for member in plan["members"]:
            if any(node["card"] in ("inventory", "intraday") for node in member["plan"]["cards"]):
                for symbol, lots in expected.items():
                    initial[member["id"], symbol] = lots
    return initial


def liquidity(data):
    capacity = Counter()
    for frame in data.frames:
        for quote in frame.get("SWQuote", []):
            if (
                quote["data_type"] == 2
                and quote["exchange"] in ("TWSE", "OTC")
                and quote["simtrade"] == 0
            ):
                capacity[frame.get("day", data.date), frame["at"], quote["symbol"]] += quote[
                    "volume"
                ]
    return capacity


def audit(plan, data, state, initial):
    """Reconcile quantities, owner, funds, and single consumption of each quote and report."""
    book = state["ledger"]
    wire = book["superpy"]
    orders = book["orders"]
    members = {member["id"] for member in plan["members"]}
    shared = plan["profile"]["account_mode"] == "shared"
    accounts = {"shared"} if shared else members
    problems = set()
    if (
        state["status"] != "completed"
        or state["cursor"] != len(data.frames)
        or state["batch_plan_id"] != plan["batch_plan_id"]
        or state["source_hash"] != data.source_hash
    ):
        problems.add("completion")
    if state["brokerMutations"] or any(
        d["code"] not in {"EXPIRED_SNAPSHOT", "EMPTY_POOL"} for d in state["diagnostics"]
    ):
        problems.add("runtime")
    if (
        set(book["accounts"]) != accounts
        or set(state["instances"]) != members
        or set(wire["orders"]) != set(orders)
    ):
        problems.add("ownership")
    if any(lots < 0 for lots in initial.values()):
        problems.add("allocation")
    positions = initial.copy()
    cash = {account: Decimal(data.opening_cash) for account in accounts}
    capacity = liquidity(data)
    consumed = Counter()
    fills = Counter()
    cancels = Counter()
    executions = {}
    acknowledgements = Counter()
    cancellations = Counter()
    sequences = set()
    reported = Counter()
    seen_numbers = set()
    prints = {
        (frame.get("day", data.date), frame["at"], quote["symbol"]): Decimal(str(quote["close"]))
        for frame in data.frames
        for quote in ticks(frame)
    }
    for oid, order in orders.items():
        mapping = wire["orders"].get(oid)
        if order["instance"] not in members or not mapping:
            problems.add("ownership")
            continue
        owner = "shared" if shared else order["instance"]
        key = mapping["scope"]
        identity = owner, key["TradeDate"], key["OrderNo"]
        request = mapping["request"]
        day, _, _ = order["at"].rpartition(" ")
        if (
            request.get("name") != superpy_contract.order_name(oid)
            or request.get("symbol") != order["symbol"]
            or request.get("qty") != order["lots"]
            or request.get("price") != order["price"]
            or request.get("action") != order["side"].title()
            or request.get("time_in_force") not in ("IOC", "ROD")
            or request.get("order_cond") != "CASH"
            or request.get("odd_lot") != "Common"
            or key.get("OrdLot") != "0"
            or key.get("OrdClass") != "0"
            or key.get("BrokerId") != "SIM"
            or key["TradeDate"] != (day or data.date)
        ):
            problems.add("request")
        if (
            identity in seen_numbers
            or key["Account"] != owner
            or key["StockID"] != order["symbol"]
            or key["Side"] != order["side"]
            or order["id"] != oid
        ):
            problems.add("ownership")
        seen_numbers.add(identity)
    for record in wire["reports"]:
        oid, row = record["id"], record["row"]
        mapping = wire["orders"].get(oid)
        if (
            oid not in orders
            or not mapping
            or any(row.get(k) != v for k, v in mapping["scope"].items())
        ):
            problems.add("report_scope")
            continue
        order = orders[oid]
        if record["kind"] == "OrderReport":
            if row.get("ErrCode") != "0":
                problems.add("ack")
            if row.get("OrderFunc") == "New":
                acknowledgements[oid] += 1
                if (
                    row.get("Qty") != order["lots"]
                    or row.get("Price") != order["price"]
                    or row.get("AfterQty") != order["lots"]
                    or row.get("TimeInForceN")
                    != ("T" if mapping["request"].get("time_in_force") == "IOC" else "R")
                ):
                    problems.add("ack")
            elif row.get("OrderFunc") == "Cancel" and row.get("AfterQty") == 0:
                cancellations[oid] += 1
            else:
                problems.add("ack")
        elif record["kind"] == "ExecReport":
            sequence = oid, row.get("MarketNoN")
            qty = row.get("DealQtyN")
            if row.get("OrderFunc") != "F" or type(qty) is not int or qty <= 0:
                problems.add("execution_identity")
                continue
            effect = record.get("effect")
            reported[oid] += qty
            if (
                sequence in sequences
                or not sequence[1]
                or effect in executions
                or not effect
                or row.get("SumQtyN") != reported[oid]
                or acknowledgements[oid] != 1
                or cancellations[oid]
            ):
                problems.add("execution_identity")
            sequences.add(sequence)
            executions[effect] = (oid, qty, row["PriceN"], row["ReportTimeN"])
        else:
            problems.add("report_scope")
    for item in book["audit"]:
        if item["kind"] not in ("fill", "cancel"):
            continue
        oid = item["order_id"]
        if oid not in orders or oid not in wire["orders"]:
            problems.add("report_scope")
            continue
        if item["kind"] == "cancel":
            cancels[oid] += item["lots"]
            continue
        order = orders[oid]
        iid = order["instance"]
        account = "shared" if shared else iid
        if account not in accounts:
            problems.add("ownership")
            continue
        qty, price = item["lots"], Decimal(item["price"])
        if executions.pop(item["effect_id"], None) != (oid, qty, item["price"], item["at"]):
            problems.add("execution_identity")
        fills[oid] += qty
        direction = 1 if order["side"] == "buy" else -1
        if direction * (price - Decimal(order["price"])) > 0:
            problems.add("limit")
        symbol = order["symbol"]
        positions[iid, symbol] += direction * qty
        if positions[iid, symbol] < 0:
            problems.add("positions")
        cash[account] -= direction * price * qty * 1000
        day = wire["orders"][oid]["scope"]["TradeDate"]
        recorded_day, _, at = item["at"].rpartition(" ")
        key = day, at, symbol
        tif = wire["orders"][oid]["request"].get("time_in_force")
        submitted = order["at"].split()[-1]
        if (
            (recorded_day or data.date) != day
            or (tif == "IOC" and submitted != at)
            or (tif == "ROD" and submitted >= at)
        ):
            problems.add("fill_time")
        if prints.get(key) != price:
            problems.add("fill_price")
        consumed[account, key] += qty
        if consumed[account, key] > capacity[key]:
            problems.add("liquidity")
    if executions:
        problems.add("execution_identity")
    for oid, order in orders.items():
        if acknowledgements[oid] != 1 or cancellations[oid] != int(cancels[oid] > 0):
            problems.add("ack")
        if (
            order["remaining_lots"]
            or order["filled_lots"] != fills[oid]
            or order["lots"] != fills[oid] + cancels[oid]
            or order["status"] != ("canceled" if cancels[oid] else "filled")
        ):
            problems.add("balance")
    actual = Counter()
    for account, values in book["accounts"].items():
        if Decimal(values["cash"]) != cash.get(account) or Decimal(values["reserved_cash"]) != 0:
            problems.add("cash")
        for row in values["positions"]:
            iid = row["instance"]
            if (
                (iid is not None and iid not in members)
                or (not shared and iid != account)
                or row["side"] != "long"
            ):
                problems.add("ownership")
            actual[iid, row["symbol"]] += row["lots"]
    if actual != positions:
        problems.add("positions")
    return sorted(problems)
