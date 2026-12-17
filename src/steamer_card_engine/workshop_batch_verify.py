"""Verify immutable SuperPy strategies together, without claiming a run slot or writing state."""

import json
from collections import Counter, defaultdict

from . import superpy_contract as broker, superpy_sim, workshop_probes
from .card_program import ProgramError, choice, digest, table
from .workshop_batch_audit import audit, liquidity, opening_positions, source_positions
from .workshop_scenarios import CHILDREN, EXITS, generation, scenarios
from .workshop_tape import tape
from .workshop_v3_plan import (
    MAX_INSTANCES,
    builtin_decks,
    compile_batch,
    effective_deck,
    normalize_profile,
)
from .workshop_v3_runtime import new_simulation, advance_simulation
from .workshop_v4_contract import RULES, deck_document
from .workshop_verify import evaluate_case, member_result


SCHEMA = "steamer-verify-batch/v1"


def verify_document(payload, workspace=None):
    """Resolve exact versions once. Private draft definitions cannot shadow pinned ones."""
    doc = table(payload, "verify", "schema profile", "decks batch_plan_id probes")
    if "batch_plan_id" in doc and not isinstance(doc["batch_plan_id"], str):
        raise ProgramError("STALE_PREVIEW", "batch_plan_id", "批次指紋不正確。")
    if "probes" in doc and not isinstance(doc["probes"], list):
        raise ProgramError("ITEM_COUNT", "probes", "請提供測例陣列。")
    choice(doc["schema"], "schema", SCHEMA)
    profile = normalize_profile(doc["profile"])
    drafts = doc.get("decks", [])
    if not isinstance(drafts, list) or len(drafts) > MAX_INSTANCES:
        raise ProgramError("ITEM_COUNT", "decks", "本次只能附上批次實際使用的組合草稿。")
    pinned = {}
    if workspace is None:
        catalog = {(g["id"], g["version"]): g for g in builtin_decks()}
    for item in profile["instances"]:
        key = item["deck_id"], item["deck_version"]
        if key in pinned:
            continue
        if workspace is None:
            pinned[key] = catalog.get(key)
        else:
            record = workspace.deck(*key)
            if record and record["status"] != "available":
                raise ProgramError(
                    "DECK_UNAVAILABLE", "profile.instances", "固定組合已封存或未通過驗證。"
                )
            pinned[key] = record["deck"] if record else None
    supplied = set()
    for draft in drafts:
        compiled = workspace.compile(draft) if workspace else deck_document(draft, lambda *_: None)
        graph = compiled["deck"]
        key = graph["id"], graph["version"]
        if key not in pinned:
            raise ProgramError("UNUSED_DRAFT", "decks", "批次未引用這份草稿。")
        if pinned[key] is not None:
            # A packet exported from this same workspace can repeat a resolved local
            # deck, but cannot replace it or introduce a second definition.
            if (
                workspace
                and "batch_plan_id" in doc
                and graph == pinned[key]
                and key not in supplied
            ):
                supplied.add(key)
                continue
            raise ProgramError(
                "DECK_CONFLICT", "decks", "組合識別與版本已存在，請用新的識別或版本。"
            )
        pinned[key] = graph
        supplied.add(key)
    return verify_batch(
        profile,
        lambda name, rev: pinned.get((name, rev)),
        expected=doc.get("batch_plan_id"),
        probes=doc.get("probes"),
    )


def _play(plan, data, *, checkpoint=False):
    state = new_simulation(plan, data)
    if checkpoint:
        # Persist and reconstruct the full engine state after the first possible fills.
        state = advance_simulation(plan, data, state, min(7, len(data.frames) - 1))
        state = json.loads(json.dumps(state, allow_nan=False))
    return advance_simulation(plan, data, state, len(data.frames))


def _summary(state, member):
    iid = member["id"]
    result = member_result(state, iid, member["plan"])
    ledger = state["ledger"]
    ids = {oid for oid, o in ledger["orders"].items() if o["instance"] == iid}
    reports = [r for r in ledger["superpy"]["reports"] if r["id"] in ids]
    nodes = state["instances"][iid]["nodes"]
    unreached = [
        nid
        for nid in member["broker"]["order_nodes"]
        if not (nodes[nid].get("order_id") or nodes[nid].get("orders"))
    ]
    return {
        "result": result,
        "source_hash": state["source_hash"],
        "broker": {
            "live": False,
            "submitted": len(ids),
            "unreached": unreached,
            "order_reports": sum(r["kind"] == "OrderReport" for r in reports),
            "exec_reports": sum(r["kind"] == "ExecReport" for r in reports),
        },
    }


def _plan(profile, lookup, data):
    return compile_batch(
        profile, lookup, data.info() | {"subscriptionLimit": data.subscription_limit}
    )


def _shared_context(member, data, ledger, isolated, actual, child):
    """Only label a difference when inventory or same-tick competition is observable."""
    iid = member["id"]
    uses_inventory = any(node["card"] == "inventory" for node in member["plan"]["cards"])
    opening = source_positions(data)["DEMO-A"] if uses_inventory else 0
    result = isolated["result"]
    contrast = {
        "orders": result["orders"],
        "filled_lots": result["filled_lots"],
        "opening_lots": opening,
        "closing_lots": opening + isolated["net_lots_change"],
        "fills": result["fills"],
        "activated_at": result["decisions"].get(child, {}).get("activated_at"),
    }
    # Competition can delay a fill. It cannot explain a wrong instrument,
    # an impossible price, or a mismatched signal from a read-only gate.
    if {
        "signal",
        "price",
        "target",
        "pool",
        "membership",
        "alerts",
        "calendar",
        "journal_from",
        "board_ignored",
        "preview_shares",
        "state",
    } & set(actual["failed_checks"]):
        return contrast, None
    if (
        uses_inventory
        and actual["opening_lots"] < opening
        and any(
            o["side"] == "sell" and o["lots"] > actual["opening_lots"]
            for o in result["order_trace"]
        )
    ):
        return contrast, {"kind": "allocation", "symbol": "DEMO-A"}
    # Compare single-strategy demand with actual consumption by the other members.
    # A mere change of account mode, or another order later in the day, proves nothing.
    capacity = liquidity(data)
    demand = Counter()
    filled = Counter()
    peers = defaultdict(Counter)
    for fill in result["fills"]:
        demand[fill["at"], fill["symbol"]] += fill["lots"]
    for entry in ledger["audit"]:
        if entry["kind"] != "fill":
            continue
        order = ledger["orders"][entry["order_id"]]
        key = entry["at"], order["symbol"]
        if order["instance"] == iid:
            filled[key] += entry["lots"]
        else:
            peers[key][order["instance"]] += entry["lots"]
    for key, wanted in demand.items():
        at, symbol = key
        day, _, time = at.rpartition(" ")
        volume = capacity[day or data.date, time, symbol]
        if filled[key] < wanted and peers[key] and wanted + sum(peers[key].values()) > volume:
            return contrast, {
                "kind": "liquidity",
                "at": at,
                "symbol": symbol,
                "capacity": volume,
                "isolated_lots": wanted,
                "actual_lots": filled[key],
                "peers": dict(peers[key]),
            }
    return contrast, None


def _replay_input(profile, docs, plan_id):
    """A portable simulation input. It contains no runtime state or user credentials."""
    shipped = {(d["id"], d["version"]): d for d in builtin_decks()}
    local = [doc for key, doc in sorted(docs.items()) if shipped.get(key) != doc]
    result = {"schema": SCHEMA, "profile": profile, "batch_plan_id": plan_id}
    if local:
        result["decks"] = local
    return result


def _check_probes(requests, base, profile, lookup, state, initial, problems):
    results = []
    for case, expect in requests:
        if case.trades:
            data = tape(base, case)
            plan = _plan(profile, lookup, data)
            observed = _play(plan, data)
            errors = audit(plan, data, observed, initial)
        else:
            data, observed, errors = base, state, problems
        answers = workshop_probes.assess(observed, expect, data.date)
        results.append(
            {
                "id": case.name,
                "source_hash": data.source_hash,
                "checks": answers,
                "failed_checks": errors,
                "passed": not errors and all(q["passed"] for q in answers),
            }
        )
    return results


def verify_batch(profile, resolve, *, expected=None, probes=None, packet=None):
    profile = normalize_profile(profile)
    if profile["source"] not in broker.SOURCES:
        raise ProgramError(
            "SUPERPY_SOURCE",
            "profile.source",
            "批次驗證只接受 SuperPy 合成資料，不會自動切換來源。",
        )
    docs = {}
    for item in profile["instances"]:
        key = item["deck_id"], item["deck_version"]
        if key not in docs:
            docs[key] = resolve(*key)

    def lookup(name, rev):
        return docs[name, rev]

    base = superpy_sim.dataset(profile["source"])
    plan = _plan(profile, lookup, base)
    if expected is not None and plan["batch_plan_id"] != expected:
        raise ProgramError("STALE_PREVIEW", "preview_id", "版本或合成資料已變更，請重新預檢。")
    replay = _replay_input(profile, docs, plan["batch_plan_id"])
    if packet is not None:
        # Only the expectations may differ from the locally resolved preview.
        # Never compile or execute a deck supplied by the operator file picker.
        table(packet, "packet", "schema profile batch_plan_id probes", "decks")
        if digest({k: v for k, v in packet.items() if k != "probes"}) != digest(replay):
            raise ProgramError(
                "STALE_PREVIEW", "packet", "檔案與目前批次不同。請重新匯出，僅新增或修改 probes。"
            )
        probes = packet["probes"]
        if not isinstance(probes, list):
            raise ProgramError("ITEM_COUNT", "probes", "請提供測例陣列。")
    requests = []
    if probes is not None:
        requests = workshop_probes.prepare(probes, plan, base)
        replay["probes"] = probes
    initial = opening_positions(plan, base)
    if any(lots < 0 for lots in initial.values()):
        raise ProgramError(
            "POSITION_ALLOCATION_REJECTED", "profile.allocations", "分配超出合成庫存。"
        )
    state = _play(plan, base)
    problems = audit(plan, base, state, initial)
    resumed = _play(plan, base, checkpoint=True)
    if resumed != state:
        problems.append("resume")
    custom = _check_probes(requests, base, profile, lookup, state, initial, problems)
    members = {}
    variants = defaultdict(list)
    by_id = {m["id"]: m for m in plan["members"]}
    for item in profile["instances"]:
        iid = item["id"]
        member = by_id[iid]
        key = item["deck_id"], item["deck_version"]
        graph = effective_deck(docs[key], item)
        allocated = {r["symbol"]: initial[iid, r["symbol"]] for r in base.universe}
        cases, gaps = scenarios(member["plan"], base, available=allocated)
        if (
            any(n["card"] == "inventory" for n in member["plan"]["cards"])
            and not initial[iid, "DEMO-A"]
        ):
            gaps.append("此實例沒有分配到 DEMO-A，出場缺少可用部位。")
        for case in cases:
            variants[case.path].append((iid, case, graph))
        members[iid] = {
            "id": iid,
            "deck_id": key[0],
            "deck_version": key[1],
            "name": member["plan"]["name"],
            "flow_id": member["flow_id"],
            "generator": generation(member["plan"]),
            "overrides": item["overrides"],
            "effective": {n["id"]: n["values"] for n in member["plan"]["cards"]},
            "baseline": _summary(state, member),
            "gaps": gaps,
            "cases": [],
        }
    # At most MAX_INSTANCES * MAX_CASES. Identical paths run once for the whole batch.
    # Never compare independent activity with a shared-account trace as if it were equivalent.
    traces = []
    for requests in variants.values():
        data = tape(base, requests[0][1])
        scenario_plan = _plan(profile, lookup, data)
        observed = _play(scenario_plan, data)
        failures = audit(scenario_plan, data, observed, initial)
        traces.append({"source_hash": data.source_hash, "failed_checks": failures})
        for iid, case, graph in requests:
            member = by_id[iid]
            child = next(
                (n["id"] for n in member["plan"]["cards"] if n["card"] in CHILDREN + EXITS), None
            )
            row = evaluate_case(
                case, _summary(observed, member), child, initial[iid, case.target], base.date
            )
            if row["failed_checks"] and profile["account_mode"] == "shared" and not failures:
                # Observe the effective graph in isolation under the very same price/volume path.
                from .workshop_v3_api import WorkshopService

                evidence = WorkshopService.run_fixture(
                    graph, data, adapter=True, include_result=True, observations=True
                )
                comparison = evaluate_case(
                    case, evidence, child, initial[iid, case.target], base.date
                )
                if not comparison["failed_checks"]:
                    contrast, context = _shared_context(
                        member, data, observed["ledger"], comparison, row, child
                    )
                    row["isolated"] = contrast
                    if context:
                        row["competition"] = context
                        row["shared_difference"] = row["failed_checks"]
                        row["failed_checks"] = []
            members[iid]["cases"].append(row)
    failed = bool(problems) or any(t["failed_checks"] for t in traces)
    incomplete = False
    for m in members.values():
        m["differences"] = sum("shared_difference" in r for r in m["cases"])
        m["failed"] = sum(bool(r["failed_checks"]) for r in m["cases"])
        failed |= bool(m["failed"])
        incomplete |= bool(m["gaps"] or m["differences"] or not m["cases"])
    automatic = "failed" if failed else "incomplete" if incomplete else "passed"
    explicit = ("passed" if all(c["passed"] for c in custom) else "failed") if custom else None
    return {
        "schema": "steamer-batch-evidence/v1",
        "live": False,
        "rules": RULES,
        "profile_id": profile["id"],
        "input": replay,
        "input_hash": digest(replay),
        "market": workshop_probes.market_inputs(base),
        "probes": custom,
        "account_mode": profile["account_mode"],
        "batch_plan_id": plan["batch_plan_id"],
        "source": base.source,
        "source_hash": base.source_hash,
        "automatic_verdict": automatic,
        "probe_verdict": explicit,
        "verdict": "failed" if explicit == "failed" else automatic,
        "baseline": {
            "broker": superpy_sim.evidence(state["ledger"]),
            "failed_checks": problems,
            "resume_equal": resumed == state,
            "status": state["status"],
            "diagnostics": [d["code"] for d in state["diagnostics"]],
        },
        "members": list(members.values()),
        "paths": traces,
        "case_count": sum(len(m["cases"]) for m in members.values()),
    }
