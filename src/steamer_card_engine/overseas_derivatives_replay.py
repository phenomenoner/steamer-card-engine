"""Synthetic overseas derivatives reports and ledger; no SDK or broker effects.

Reference fields: SuperPy futForeign orderCreate, accountOrderReport,
accountExecReport, and accountPositionDetail documentation. This fixture is not SDK data.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value


def _positive(value: object, field: str) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"invalid {field}") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{field} must be positive and finite")
    return result


def _identity(row: dict) -> tuple[str, str, str, str, str] | None:
    keys = ("account", "broker", "trade_date", "exchange", "order_id")
    if any(not isinstance(row.get(key), str) or not row[key].strip() for key in keys):
        return None
    date.fromisoformat(row["trade_date"])
    return tuple(row[key] for key in keys)


def replay(document: dict) -> dict:
    if document.get("schema") != "steamer-overseas-derivatives/v1" or document.get("origin") != "synthetic":
        raise ValueError("synthetic overseas derivatives fixture required")
    account = _text(document["account"], "account")
    contracts = {}
    for contract in document["contracts"]:
        exchange = _text(contract["exchange"], "exchange")
        product = _text(contract["product"], "product")
        expiry = date.fromisoformat(contract["expiry"])
        kind = contract["kind"]
        if kind not in {"future", "option"}:
            raise ValueError("invalid contract kind")
        cid = f"{exchange}:{product}:{expiry.isoformat()}:{kind}"
        if kind == "option":
            _positive(contract.get("strike"), "strike")
            if contract.get("right") not in {"call", "put"}:
                raise ValueError("option requires call or put")
            cid += f":{contract['right']}:{contract['strike']}"
        elif "right" in contract or "strike" in contract:
            raise ValueError("future must not specify option terms")
        if contract.get("id") != cid or cid in contracts:
            raise ValueError("unique explicitly identified contract required")
        _positive(contract["tick"], "tick")
        _positive(contract["multiplier"], "multiplier")
        _text(contract["currency"], "currency")
        _text(contract["terms_source"], "terms source")
        contracts[cid] = deepcopy(contract)
    coverage = document["market_data_coverage"]
    if not isinstance(coverage, list):
        raise ValueError("market data coverage must be a list")
    allowed = set()
    for item in coverage:
        cid = item["contract"]
        if cid not in contracts or item.get("exchange") != contracts[cid]["exchange"]:
            raise ValueError("coverage must match explicit contract and exchange")
        fields = item["fields"]
        if not isinstance(fields, list) or not fields or any(not isinstance(x, str) or not x for x in fields):
            raise ValueError("coverage fields must be a nonempty list")
        _text(item["source"], "coverage source")
        allowed.update((cid, field) for field in fields)
    orders = {}
    seen_reports = set()
    seen_executions = set()
    ledger = {}
    results = []
    snapshots = []
    for event in document["events"]:
        kind = event["kind"]
        result = {"id": event["id"], "kind": kind, "status": "rejected", "reason": None}
        cid = event.get("contract")
        if event.get("account") != account:
            result["reason"] = "account_mismatch"
        elif cid not in contracts:
            result["reason"] = "unknown_or_alias_contract"
        elif event.get("exchange") != contracts[cid]["exchange"]:
            result["reason"] = "exchange_mismatch"
        elif kind == "quote":
            field = event.get("field")
            if (cid, field) not in allowed:
                result["reason"] = "market_data_not_declared"
            else:
                try:
                    _positive(event.get("value"), "quote value")
                    result.update(status="observed", reason="synthetic_coverage_only", value=event["value"])
                except ValueError:
                    result["reason"] = "invalid_quote"
        elif kind == "order_intent":
            local_id = event.get("intent_id")
            if not isinstance(local_id, str) or not local_id.strip():
                result["reason"] = "missing_intent_identity"
            else:
                result.update(status="recorded", reason="local_intent_only", intent_id=local_id)
        elif kind == "order_report":
            identity = _identity(event)
            report = event.get("report_id")
            if identity is None or not isinstance(report, str) or not report.strip():
                result["status"] = "unresolved"
                result["reason"] = "incomplete_report_identity"
            elif (identity, report) in seen_reports:
                result["reason"] = "duplicate_order_report"
            elif identity in orders and orders[identity] != cid:
                result["reason"] = "identity_contract_conflict"
            else:
                orders[identity] = cid
                seen_reports.add((identity, report))
                result.update(status="recorded", identity=list(identity), report_id=report)
        elif kind == "exec_report":
            identity = _identity(event)
            execution = event.get("execution_id")
            lots = event.get("lots")
            if identity is None or not isinstance(execution, str) or not execution.strip():
                result.update(status="unresolved", reason="incomplete_execution_identity")
            elif identity not in orders or orders[identity] != cid:
                result.update(status="unresolved", reason="order_identity_not_matched")
            elif (identity, execution) in seen_executions:
                result["reason"] = "duplicate_execution"
            elif isinstance(lots, bool) or not isinstance(lots, int) or lots <= 0 or event.get("side") not in {"buy", "sell"}:
                result["reason"] = "invalid_execution_quantity_or_side"
            else:
                try:
                    _positive(event.get("price"), "execution price")
                    seen_executions.add((identity, execution))
                    ledger[cid] = ledger.get(cid, 0) + (lots if event["side"] == "buy" else -lots)
                    result.update(status="recorded", identity=list(identity), execution_id=execution,
                                  lots=lots, price=event["price"])
                except ValueError:
                    result["reason"] = "invalid_execution_price"
        elif kind == "position_snapshot":
            lots = event.get("net_lots")
            if isinstance(lots, bool) or not isinstance(lots, int):
                result["reason"] = "invalid_position"
            else:
                snapshots.append({"contract": cid, "net_lots": lots, "source_id": event["id"]})
                result.update(status="recorded", reason="source_snapshot_not_reconciled")
        else:
            result["reason"] = "unsupported_event"
        results.append(result)
    return {"schema": "steamer-overseas-derivatives-result/v1", "origin": "synthetic",
            "account": account, "contracts": list(contracts.values()), "results": results,
            "execution_ledger_net_lots": ledger, "position_snapshots": snapshots,
            "broker_mutations": 0, "entitlement": "not_established",
            "limitations": ["coverage, product terms and reports are synthetic fixture declarations",
                            "execution ledger starts at zero and is not reconciled with snapshots",
                            "identity matching is fixture-scoped, not verified broker reconciliation",
                            "no expiry, exchange session, balance, margin or live order authority validated"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        doc = json.loads(args.fixture.read_text(encoding="utf-8-sig"))
        print(json.dumps(replay(doc), indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"overseas derivatives: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
