"""Local-only account snapshot and paper replay; no broker SDK or live effects."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path

from .card_program import ProgramError, compile_plan, identifier, load_plan
from .offline_replay import evaluate
from .offline_account_queries import OfflineAccountQueries


class OfflineBroker:
    """One synthetic account, backed exclusively by an in-memory fixture replay."""

    def __init__(self, account: str, mode: str, artifact: dict, target: dict, scenario: dict,
                 *, account_fixture: dict | None = None):
        self.account = identifier(account, "account")
        if mode not in {"observe", "paper"}:
            raise ValueError("mode must be observe or paper")
        session = scenario.get("session_fixture")
        fixture_account = session.get("account") if isinstance(session, dict) else None
        if fixture_account is not None and fixture_account != account:
            raise ValueError("account does not match scenario session fixture")
        self.mode = mode
        plan = deepcopy(load_plan(artifact))
        if mode == "observe":
            plan["plan"]["cards"] = []
        fixture = deepcopy(scenario)
        if mode == "observe":
            fixture.pop("expected", None)
        result = evaluate(plan, target, fixture)
        if result["status"] != "ok":
            raise ValueError(f"fixture replay did not complete: {result['status']}")
        self._result = result
        self._queries = (OfflineAccountQueries(account, account_fixture)
                         if account_fixture is not None else None)

    def _check_account(self, account: str) -> None:
        if account != self.account:
            raise PermissionError("account mismatch")

    def balances(self, account: str) -> dict:
        self._check_account(account)
        return {"account": account, "mode": self.mode, "cash": self._result["cash"]}

    def positions(self, account: str) -> dict:
        self._check_account(account)
        return {"account": account, "mode": self.mode,
                "positions": deepcopy(self._result["positions"])}

    def orders(self, account: str) -> dict:
        self._check_account(account)
        return {"account": account, "mode": self.mode,
                "orders": deepcopy(self._result["orders"])}

    def trade_effects(self, account: str) -> dict:
        self._check_account(account)
        return {"account": account, "mode": self.mode, "broker_mutations": 0,
                "events": deepcopy([event for event in self._result["trace"]
                                    if event["kind"] in {"intent", "paper_order", "paper_fill",
                                                         "risk_denied"}])}

    def _inquiries(self, account: str) -> OfflineAccountQueries:
        self._check_account(account)
        if self._queries is None:
            raise ValueError("no account query fixture supplied")
        return self._queries

    def settlements(self, account: str) -> dict:
        return self._inquiries(account).settlements(account)

    def realized_pnl(self, account: str) -> dict:
        return self._inquiries(account).realized_pnl(account)

    def dataset(self, account: str, name: str, fields: list[str]) -> dict:
        return self._inquiries(account).dataset(account, name, fields)
    def _deny_trade(self, account: str, operation: str) -> None:
        self._check_account(account)
        if self.mode == "observe":
            raise PermissionError(f"{operation} denied in read-only observe mode")
        raise NotImplementedError(f"manual {operation} is unavailable; paper mode replays fixture only")

    def submit(self, account: str, *args, **kwargs) -> None:
        self._deny_trade(account, "submit")

    def modify(self, account: str, *args, **kwargs) -> None:
        self._deny_trade(account, "modify")

    def cancel(self, account: str, *args, **kwargs) -> None:
        self._deny_trade(account, "cancel")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Example: python -m steamer_card_engine.offline_broker --account demo "
        "--mode paper --card examples/offline/tw-oco.toml --symbol DEMO_A "
        "--target examples/offline/tw-fixture-v1.json "
        "--scenario examples/offline/tw-oco-exit.json"))
    parser.add_argument("--account", required=True, help="Synthetic fixture account")
    parser.add_argument("--mode", choices=("observe", "paper"), required=True)
    parser.add_argument("--card", type=Path, required=True)
    parser.add_argument("--symbol", required=True, help="Card position_symbol binding")
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--queries", type=Path, help="synthetic account inquiry fixture")
    parser.add_argument("--dataset", help="name of a dataset declared in the inquiry fixture")
    parser.add_argument("--field", action="append", default=[], help="dataset field to return")
    args = parser.parse_args()
    if bool(args.dataset) != bool(args.field) or (args.dataset and args.queries is None):
        parser.error("--dataset and --field require each other and --queries")
    try:
        artifact = compile_plan(card=args.card, bindings={"position_symbol": args.symbol})
        target = json.loads(args.target.read_text(encoding="utf-8-sig"))
        scenario = json.loads(args.scenario.read_text(encoding="utf-8-sig"))
        account_fixture = (json.loads(args.queries.read_text(encoding="utf-8-sig"))
                           if args.queries else None)
        broker = OfflineBroker(args.account, args.mode, artifact, target, scenario,
                               account_fixture=account_fixture)
        output = {"balances": broker.balances(args.account),
                  "positions": broker.positions(args.account),
                  "orders": broker.orders(args.account),
                  "trade_effects": broker.trade_effects(args.account)}
        if account_fixture is not None:
            output["settlements"] = broker.settlements(args.account)
            output["realized_pnl"] = broker.realized_pnl(args.account)
        if args.dataset:
            output["dataset"] = broker.dataset(args.account, args.dataset, args.field)
        print(json.dumps(output, indent=2))
    except (OSError, ValueError, ProgramError, KeyError, TypeError) as error:
        parser.exit(2, f"offline broker: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
