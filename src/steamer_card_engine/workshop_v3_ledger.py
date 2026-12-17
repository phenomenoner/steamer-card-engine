"""Offline V3 paper ledger. All persisted state is JSON compatible."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation


def _id(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _lots(value):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("lots must be a positive integer")
    return value


def _money(value, *, zero=False):
    try:
        if not isinstance(value, str):
            raise ValueError("money must be a decimal string")
        result = Decimal(value)
        if not result.is_finite() or result < 0 or (not zero and result == 0):
            raise ValueError("money must be positive and finite")
        return result
    except InvalidOperation as exc:
        raise ValueError("invalid decimal") from exc


def create_ledger(mode, instances: list[str], opening_cash: str):
    if mode not in ("independent", "shared") or not isinstance(instances, list) or not instances:
        raise ValueError("invalid account mode or instances")
    for instance in instances:
        _id(instance, "instance")
    if len(set(instances)) != len(instances) or (mode == "independent" and "shared" in instances):
        raise ValueError("duplicate or reserved instance")
    cash = str(_money(opening_cash, zero=True))
    keys = ["shared"] if mode == "shared" else instances
    return {"mode": mode, "instances": list(instances), "accounts": {
        key: {"cash": cash, "reserved_cash": "0", "positions": []} for key in keys},
        "orders": {}, "audit": [], "effects": {}, "seed": None}


def _account(ledger, instance):
    if instance not in ledger["instances"]:
        raise ValueError("unknown instance")
    return ledger["accounts"]["shared" if ledger["mode"] == "shared" else instance]


def _position(account, instance, symbol, side):
    return next((p for p in account["positions"] if p["instance"] == instance
                 and p["symbol"] == symbol and p["side"] == side), None)


def _add(account, instance, symbol, side, lots, price):
    p = _position(account, instance, symbol, side)
    if p:
        p["basis"] = str((Decimal(p["basis"]) * p["lots"] + price * lots) / (p["lots"] + lots))
        p["lots"] += lots
    else:
        account["positions"].append({"instance": instance, "symbol": symbol, "side": side,
                                     "lots": lots, "basis": str(price)})


def seed_positions(ledger, rows: list[dict], allocations: list[dict], *, inventory_instances=None):
    if not isinstance(rows, list) or not isinstance(allocations, list):
        raise ValueError("rows and allocations must be lists")
    # Construct everything separately so a bad allocation cannot partially seed an account.
    totals = {}
    for row in rows:
        symbol = _id(row.get("symbol"), "symbol")
        lots, basis = _lots(row.get("lots")), _money(str(row.get("basis")))
        total, cost = totals.get(symbol, (0, Decimal(0)))
        totals[symbol] = (total + lots, cost + basis * lots)
    allocated = {}
    if ledger["mode"] == "independent" and allocations:
        raise ValueError("allocations require shared mode")
    for row in allocations:
        instance, symbol, lots = _id(row.get("instance"), "instance"), _id(row.get("symbol"), "symbol"), _lots(row.get("lots"))
        _account(ledger, instance)
        key = (instance, symbol)
        if key in allocated or symbol not in totals:
            raise ValueError("duplicate or unknown allocation")
        allocated[key] = lots
    for symbol, (lots, _) in totals.items():
        if sum(n for (i, s), n in allocated.items() if s == symbol) > lots:
            raise ValueError("allocation exceeds inventory")
    recipients = sorted(ledger["instances"]) if inventory_instances is None else sorted(inventory_instances)
    if any(instance not in ledger["instances"] for instance in recipients):
        raise ValueError("unknown inventory instance")
    seed = {"rows": deepcopy(rows), "allocations": deepcopy(allocations)}
    if inventory_instances is not None:
        seed["inventory_instances"] = recipients
    if ledger["seed"] is not None:
        if ledger["seed"] != seed:
            raise ValueError("conflicting seed")
        return snapshot(ledger)
    if ledger["orders"]:
        raise ValueError("cannot seed after order submission")
    for symbol, (lots, cost) in totals.items():
        basis = cost / lots
        if ledger["mode"] == "independent":
            for instance in recipients:
                _add(_account(ledger, instance), instance, symbol, "long", lots, basis)
        else:
            account = ledger["accounts"]["shared"]
            for (instance, name), quantity in allocated.items():
                if name == symbol:
                    _add(account, instance, symbol, "long", quantity, basis)
            remainder = lots - sum(n for (i, s), n in allocated.items() if s == symbol)
            if remainder:
                _add(account, None, symbol, "long", remainder, basis)
    ledger["seed"] = seed
    ledger["audit"].append({"kind": "seed", "rows": deepcopy(rows), "allocations": deepcopy(allocations)})
    return snapshot(ledger)


def positions_for(ledger, instance):
    account = _account(ledger, instance)
    return [{k: p[k] for k in ("symbol", "lots", "basis", "side")} for p in account["positions"]
            if p["instance"] == instance and p["lots"] > 0]


def _view(order):
    return {k: order[k] for k in ("id", "instance", "symbol", "side", "lots", "price", "filled_lots", "remaining_lots", "status")}


def _refresh(ledger):
    for account in ledger["accounts"].values():
        account["reserved_cash"] = "0"
    for order in ledger["orders"].values():
        if order["side"] in ("buy", "short", "cover"):
            account = _account(ledger, order["instance"])
            account["reserved_cash"] = str(Decimal(account["reserved_cash"]) + Decimal(order["price"]) * order["remaining_lots"] * 1000)


def validate_submission(ledger, order: dict) -> tuple[dict, dict | None]:
    """Check cash, sellable lots and duplicate intents before contacting a gateway."""
    if not isinstance(order, dict):
        raise ValueError("order must be a mapping")
    request = {key: order.get(key) for key in ("id", "instance", "symbol", "side", "lots", "price", "at")}
    for key in ("id", "instance", "symbol", "at"):
        _id(request[key], key)
    account = _account(ledger, request["instance"])
    if request["side"] not in ("buy", "sell", "short", "cover"):
        raise ValueError("invalid side")
    _lots(request["lots"])
    price = _money(request["price"])
    prior = ledger["orders"].get(request["id"])
    if prior:
        if prior["request"] != request:
            raise ValueError("conflicting order id")
        return request, _view(prior)
    if request["side"] in ("sell", "cover"):
        position = _position(account, request["instance"], request["symbol"], "long" if request["side"] == "sell" else "short")
        reserved = sum(o["remaining_lots"] for o in ledger["orders"].values()
                       if o["instance"] == request["instance"] and o["symbol"] == request["symbol"] and o["side"] == request["side"])
        if request["lots"] > (position["lots"] if position else 0) - reserved:
            raise ValueError("position unavailable")
    if request["side"] != "sell" and price * request["lots"] * 1000 > Decimal(account["cash"]) - Decimal(account["reserved_cash"]):
        raise ValueError("cash unavailable")
    return request, None


def submit(ledger, order: dict) -> dict:
    request, prior = validate_submission(ledger, order)
    if prior is not None:
        return prior
    result = {**request, "filled_lots": 0, "remaining_lots": request["lots"], "status": "working", "request": request}
    ledger["orders"][request["id"]] = result
    _refresh(ledger)
    ledger["audit"].append({"kind": "submit", "order": _view(result), "at": request["at"]})
    return _view(result)


def _effect(ledger, effect_id, payload):
    _id(effect_id, "effect id")
    prior = ledger["effects"].get(effect_id)
    if prior is not None:
        if prior["request"] != payload:
            raise ValueError("conflicting effect id")
        return deepcopy(prior["result"])
    return None


def fill(ledger, order_id, fill_id, lots, price, at) -> dict:
    payload = {"kind": "fill", "order_id": order_id, "lots": lots, "price": price, "at": at}
    previous = _effect(ledger, fill_id, payload)
    if previous is not None:
        return previous
    _id(at, "at")
    _lots(lots)
    value = _money(price)
    order = ledger["orders"].get(order_id)
    if order is None or lots > order["remaining_lots"]:
        raise ValueError("unknown order or fill exceeds remainder")
    limit = Decimal(order["price"])
    if (order["side"] in ("buy", "cover") and value > limit) or (order["side"] in ("sell", "short") and value < limit):
        raise ValueError("fill violates limit")
    account = _account(ledger, order["instance"])
    amount = value * lots * 1000
    # A short reserves its limit but can fill at a higher price; it credits cash.
    if order["side"] in ("buy", "cover"):
        account["cash"] = str(Decimal(account["cash"]) - amount)
    else:
        account["cash"] = str(Decimal(account["cash"]) + amount)
    side = order["side"]
    if side in ("buy", "short"):
        _add(account, order["instance"], order["symbol"], "long" if side == "buy" else "short", lots, value)
    else:
        position = _position(account, order["instance"], order["symbol"], "long" if side == "sell" else "short")
        position["lots"] -= lots
    order["filled_lots"] += lots
    order["remaining_lots"] -= lots
    order["status"] = "filled" if not order["remaining_lots"] else "partially_filled"
    _refresh(ledger)
    result = _view(order)
    ledger["effects"][fill_id] = {"request": payload, "result": deepcopy(result)}
    ledger["audit"].append({**payload, "effect_id": fill_id, "account_cash": account["cash"], "positions": deepcopy(account["positions"])})
    return result


def cancel(ledger, order_id, receipt_id, at) -> dict:
    payload = {"kind": "cancel", "order_id": order_id, "at": at}
    previous = _effect(ledger, receipt_id, payload)
    if previous is not None:
        return previous
    _id(at, "at")
    order = ledger["orders"].get(order_id)
    if order is None or not order["remaining_lots"]:
        raise ValueError("order not cancelable")
    canceled = order["remaining_lots"]
    order["remaining_lots"] = 0
    order["status"] = "canceled"
    _refresh(ledger)
    result = _view(order)
    ledger["effects"][receipt_id] = {"request": payload, "result": deepcopy(result)}
    ledger["audit"].append({**payload, "effect_id": receipt_id, "lots": canceled})
    return result


def snapshot(ledger) -> dict:
    return deepcopy({key: ledger[key] for key in ("mode", "accounts", "orders", "audit")})



def amend(ledger, order_id, receipt_id, price, at) -> dict:
    """Change only an active order's limit, with an idempotent paper receipt."""
    payload = {"kind": "amend", "order_id": order_id, "price": price, "at": at}
    previous = _effect(ledger, receipt_id, payload)
    if previous is not None:
        return previous
    _id(at, "at")
    value = _money(price)
    order = ledger["orders"].get(order_id)
    if order is None or not order["remaining_lots"]:
        raise ValueError("order not amendable")
    account = _account(ledger, order["instance"])
    if order["side"] in ("buy", "short", "cover"):
        old_reserve = Decimal(order["price"]) * order["remaining_lots"] * 1000
        new_reserve = value * order["remaining_lots"] * 1000
        if new_reserve > Decimal(account["cash"]) - Decimal(account["reserved_cash"]) + old_reserve:
            raise ValueError("cash unavailable")
    order["price"] = price
    _refresh(ledger)
    result = _view(order)
    ledger["effects"][receipt_id] = {"request": payload, "result": deepcopy(result)}
    ledger["audit"].append({**payload, "effect_id": receipt_id, "order": deepcopy(result),
                            "account_cash": account["cash"], "reserved_cash": account["reserved_cash"]})
    return result


def allocate(ledger, instance, symbol, lots, receipt_id, at, *, from_instance=None) -> dict:
    """Assign unreserved shared long lots from the unassigned pool or a named owner."""
    payload = {"kind": "allocate", "instance": instance, "symbol": symbol, "lots": lots,
               "from_instance": from_instance, "at": at}
    previous = _effect(ledger, receipt_id, payload)
    if previous is not None:
        return previous
    _id(at, "at")
    _id(symbol, "symbol")
    _lots(lots)
    if ledger["mode"] != "shared":
        raise ValueError("allocation requires shared mode")
    account = _account(ledger, instance)
    if from_instance is not None:
        _account(ledger, from_instance)
        if from_instance == instance:
            raise ValueError("source and destination must differ")
    position = _position(account, from_instance, symbol, "long")
    reserved = sum(order["remaining_lots"] for order in ledger["orders"].values()
                   if order["instance"] == from_instance and order["symbol"] == symbol
                   and order["side"] == "sell")
    if lots > (position["lots"] if position else 0) - reserved:
        raise ValueError("unreserved source position unavailable")
    basis = Decimal(position["basis"])
    position["lots"] -= lots
    _add(account, instance, symbol, "long", lots, basis)
    result = {"instance": instance, "symbol": symbol, "lots": lots,
              "from_instance": from_instance, "basis": str(basis), "receipt_id": receipt_id, "at": at}
    ledger["effects"][receipt_id] = {"request": payload, "result": deepcopy(result)}
    ledger["audit"].append({**payload, "effect_id": receipt_id, "basis": str(basis),
                            "positions": deepcopy(account["positions"])})
    return result
