"""Bounded, repeatable branch checks on synthetic SuperPy wire data only."""

from decimal import Decimal

from . import superpy_sim
from .workshop_observation_cases import observe_nodes
from .workshop_scenarios import CHILDREN, EXITS, generation, scenarios
from .workshop_tape import tape
from .workshop_v4_contract import RULES


def member_result(state, iid, graph=None):
    """The same bounded projection for an isolated receipt and a batch member."""
    ledger = state["ledger"]
    nodes = state["instances"][iid]["nodes"]
    orders = {k: v for k, v in ledger["orders"].items() if v["instance"] == iid}
    fills = [
        event
        for event in ledger["audit"]
        if event["kind"] == "fill" and event["order_id"] in orders
    ]
    triggered = [
        key
        for key, node in nodes.items()
        if node.get("order_id")
        or any(field in node["outputs"] for field in ("intent", "order", "signal"))
    ]
    return {
        "orders": len(orders),
        "filled_lots": sum(row["filled_lots"] for row in orders.values()),
        "triggered_nodes": triggered,
        "decisions": {
            key: {
                k: node[k]
                for k in ("trigger", "branch", "armed", "activated_at", "sold", "detail")
                if k in node
            }
            for key, node in nodes.items()
            if node.get("armed")
            or node.get("trigger")
            or node.get("branch")
            or node.get("activated_at")
        },
        "order_trace": [
            {
                k: order[k]
                for k in (
                    "symbol",
                    "side",
                    "lots",
                    "price",
                    "at",
                    "filled_lots",
                    "remaining_lots",
                    "status",
                )
            }
            for order in list(orders.values())[:16]
        ],
        "orders_truncated": len(orders) > 16,
        "fills": [
            {
                "symbol": orders[row["order_id"]]["symbol"],
                "side": orders[row["order_id"]]["side"],
                "lots": row["lots"],
                "price": row["price"],
                "at": row["at"],
            }
            for row in fills[:16]
        ],
        "fills_truncated": len(fills) > 16,
        "notification_nodes": [
            key for key, node in nodes.items() if "notification" in node["outputs"]
        ],
        **({"observations": observe_nodes(nodes, graph)} if graph is not None else {}),
    }


def _run(deck, data):
    from .workshop_v3_api import WorkshopService

    return WorkshopService.run_fixture(
        deck, data, adapter=True, include_result=True, observations=True
    )


def evaluate_case(case, evidence, child, inventory, session):
    result, broker = evidence["result"], evidence["broker"]
    orders = result["order_trace"]
    decision = result["decisions"].get(child, {})
    # ROD wire times are local HH:MM. Immediate child fills also carry the
    # first day's date. Never strip a different day, or any day on a schedule.
    dated = any(" " in step.at for step in case.trades)

    def stamp(row):
        return row["at"] if dated else row["at"].removeprefix(session + " ")

    expected = [(o.side, o.lots, o.status) for o in case.orders]
    actual = [(o["side"], o["lots"], o["status"]) for o in orders]
    filled = [o.filled for o in case.orders]
    checks = {
        "orders": actual == expected and not result["orders_truncated"],
        "reports": broker["submitted"] == len(expected)
        and broker["order_reports"] >= len(expected)
        and broker["exec_reports"] == len(result["fills"])
        and not result["fills_truncated"],
        "quantity": [o["filled_lots"] for o in orders] == filled
        and result["filled_lots"] == sum(filled)
        and all(not o["remaining_lots"] for o in orders),
        "order_time": [stamp(o) for o in orders] == [o.at for o in case.orders],
        "branch": decision.get("branch") == case.branch,
        "armed": bool(decision.get("armed")) == bool(case.armed),
        "activation": decision.get("activated_at") == case.activated,
    }

    def market_price(at, symbol=case.target):
        return next(
            (
                step.price
                for step in reversed(case.trades)
                if not step.odd
                and step.at <= at
                and step.symbol == symbol
                and step.at.rpartition(" ")[0] == at.rpartition(" ")[0]
            ),
            None,
        )

    checks["target"] = all(o["symbol"] == case.target for o in orders)
    observed = [
        record["trigger"]
        for key, record in result["decisions"].items()
        if (not case.signal or key != child) and record.get("trigger")
    ]
    if case.signal:
        symbol, at, branch = case.signal
        checks["signal"] = len(observed) == 1 and (
            observed[0].get("symbol") == symbol
            and observed[0].get("at") == at
            and observed[0].get("branch") == branch
            and Decimal(observed[0].get("price", "-1")) == market_price(at, symbol)
        )
    elif not case.orders:
        checks["signal"] = not observed

    if case.fills is not None:
        checks["fills"] = (
            tuple((stamp(f), f["side"], f["lots"]) for f in result["fills"]) == case.fills
        )
    checks["price"] = all(
        Decimal(f["price"]) == market_price(stamp(f)) and f["symbol"] == case.target
        for f in result["fills"]
    )
    if case.limits is not None:
        checks["limits"] = tuple(Decimal(o["price"]) for o in orders) == case.limits
    facts = result.get("observations", {})
    for nid, expected_facts in case.observations.items():
        for key, value in expected_facts.items():
            if facts.get(nid, {}).get(key) != value:
                checks[key] = False
    if case.armed:
        levels = decision.get("armed", {})
        checks["basis"] = (
            tuple(Decimal(levels.get(field, "-1")) for field in ("basis", "take", "loss"))
            == case.armed
        )
    if case.branch:
        trigger = decision.get("trigger", {})
        at = case.orders[-1].at
        checks["trigger"] = trigger.get("at") == at and Decimal(
            trigger.get("price", "-1")
        ) == market_price(at)
    net = sum(o["filled_lots"] * (1 if o["side"] == "buy" else -1) for o in orders)
    changes = [
        {
            "at": tick.at,
            "price": str(tick.price),
            "volume": tick.volume,
            "symbol": tick.symbol,
            **({"odd": True} if tick.odd else {}),
        }
        for tick in case.trades
    ]
    return {
        "id": case.name,
        "prices": [step["price"] for step in changes],
        "steps": changes,
        "previous_volume": dict(case.previous_volume),
        "source_hash": evidence["source_hash"],
        "expected": {
            "target": case.target,
            "signal": case.signal,
            "orders": expected,
            "filled": filled,
            "branch": case.branch,
            "armed": bool(case.armed),
            "activated_at": case.activated,
            "order_times": [o.at for o in case.orders],
            "fills": case.fills,
            "limits": [str(v) for v in case.limits] if case.limits is not None else None,
            "observations": case.observations,
        },
        "failed_checks": [k for k, ok in checks.items() if not ok],
        "net_lots_change": net,
        "opening_lots": inventory,
        "closing_lots": inventory + net,
        "result": result,
        "broker": broker,
    }


def verify(compiled):
    """No publication receipt. Each case starts a fresh ledger under the unchanged graph."""
    deck = compiled["deck"]
    base = superpy_sim.dataset(compiled["broker"]["source"])
    baseline = _run(deck, base)
    cases, gaps = scenarios(compiled["plan"], base)
    child = next((n["id"] for n in deck["cards"] if n["card"] in CHILDREN + EXITS), None)
    inventory = 0
    if any(n["card"] in ("inventory", "intraday") for n in deck["cards"]):
        rows = next((f["InventorySum"] for f in base.frames if "InventorySum" in f), [])
        inventory = sum(r["lots"] for r in superpy_sim.inventory(rows) if r["symbol"] == "DEMO-A")
    results = [
        evaluate_case(case, _run(deck, tape(base, case)), child, inventory, base.date)
        for case in cases
    ]
    failed = [r["id"] for r in results if r["failed_checks"]]
    return {
        "schema": "steamer-verify/v1",
        "generator": generation(compiled["plan"]),
        "live": False,
        "rules": RULES,
        "execution_fingerprint": compiled["execution_fingerprint"],
        "baseline": baseline,
        "verdict": "failed" if failed else "incomplete" if gaps or not results else "passed",
        "failed": failed,
        "gaps": gaps,
        "cases": results,
    }
