"""Local paper-order authorization bound to the state that was previewed."""

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from threading import Lock

from .card_program import ProgramError, choice, digest, identifier, integer, price, table
from .taiwan_market import BOARD_LOT, SessionPhase, session_phase, stock_tick


TAIWAN_TIME = timezone(timedelta(hours=8))


def _time(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Authorization time must include an offset")
    return stamp.astimezone(TAIWAN_TIME)


@dataclass(frozen=True)
class Context:
    account: str
    operator: str
    market: str
    venue: str
    session: str
    mode: str
    plan: str
    trade_date: date
    max_notional: Decimal

    @classmethod
    def read(cls, value: dict):
        data = table(value, "context",
                     "account operator market venue session mode plan date max_notional")
        return cls(
            identifier(data["account"], "context.account"),
            identifier(data["operator"], "context.operator"),
            choice(data["market"], "context.market", "TW"),
            choice(data["venue"], "context.venue", "TWSE"),
            choice(data["session"], "context.session", BOARD_LOT),
            choice(data["mode"], "context.mode", "observe", "paper"),
            identifier(data["plan"], "context.plan"),
            date.fromisoformat(data["date"]),
            Decimal(price(data["max_notional"], "context.max_notional")),
        )


@dataclass(frozen=True)
class Preview:
    id: str
    generation: int
    context: Context
    symbol: str
    side: str
    quantity: int
    limit: str
    notional: str
    expires: datetime


class PaperAuthority:
    def __init__(self, context: Context, ttl_ms: int):
        self._context = context
        self._ttl = timedelta(milliseconds=integer(ttl_ms, "ttl_ms", 1, 60000))
        self._generation = 1
        self._pending: Preview | None = None
        self._requests: dict[str, tuple[Preview, str]] = {}
        self._committed: dict[str, dict] = {}
        self._lock = Lock()
        self._last_time: datetime | None = None

    def _advance(self, at: datetime) -> None:
        if self._last_time is not None and at < self._last_time:
            raise ProgramError("CLOCK_REGRESSION", "at", "Paper authorization time regressed")
        self._last_time = at

    def replace(self, context: Context, at: datetime) -> None:
        with self._lock:
            self._advance(at)
            self._context = context
            self._generation += 1

    def preview(self, request: dict, at: datetime) -> Preview:
        request = table(request, "request", "id operator symbol side shares limit")
        key = identifier(request["id"], "request.id")
        operator = identifier(request["operator"], "request.operator")
        symbol = identifier(request["symbol"], "request.symbol")
        side = choice(request["side"], "request.side", "buy", "sell")
        shares = integer(request["shares"], "request.shares", 1, 1_000_000_000)
        limit = Decimal(price(request["limit"], "request.limit"))
        with self._lock:
            self._advance(at)
            context = self._context
            calendar = frozenset({context.trade_date})
            if context.mode != "paper" or operator != context.operator:
                raise ProgramError("PAPER_AUTHORITY_REQUIRED", "request.operator",
                                   "Authorized paper operator is required")
            request_hash = digest(request)
            previous = self._requests.get(key)
            if previous is not None:
                ticket, original_request = previous
                if (ticket.generation == self._generation and request_hash == original_request
                        and (ticket is self._pending or ticket.id in self._committed)):
                    return ticket
                raise ProgramError("PAPER_REQUEST_REUSED", "request.id",
                                   "Use a new request ID for a new preview")
            if session_phase(at, context.session, calendar) != SessionPhase.CONTINUOUS:
                raise ProgramError("SESSION_INELIGIBLE", "at", "Paper session is outside its window")
            if shares % 1000 or limit % stock_tick(limit, context.venue, context.trade_date):
                raise ProgramError("INVALID_PAPER_UNITS", "request",
                                   "Whole lots and valid stock price steps are required")
            notional = shares * limit
            if notional > context.max_notional:
                raise ProgramError("PAPER_NOTIONAL_EXCEEDED", "request", "Order exceeds its limit")
            identity = digest([key, self._generation, request, at.isoformat()])
            self._pending = Preview(identity, self._generation, context, symbol, side, shares,
                                    str(limit), str(notional), at + self._ttl)
            self._requests[key] = (self._pending, request_hash)
            return self._pending

    def confirm(self, preview_id: str, operator: str, at: datetime) -> dict:
        with self._lock:
            self._advance(at)
            prior = self._committed.get(preview_id)
            if operator != self._context.operator or self._context.mode != "paper":
                raise ProgramError("PAPER_AUTHORITY_REQUIRED", "operator", "Paper authority changed")
            if prior is not None and prior["generation"] == self._generation:
                return {**prior, "duplicate": True}
            ticket = self._pending
            if ticket is None or ticket.id != preview_id or ticket.generation != self._generation:
                raise ProgramError("STALE_PREVIEW", "preview_id", "Preview no longer identifies state")
            if (at >= ticket.expires or session_phase(
                at, ticket.context.session, frozenset({ticket.context.trade_date}),
            ) != SessionPhase.CONTINUOUS):
                raise ProgramError("EXPIRED_PREVIEW", "at", "Preview ended before confirmation")
            effect = {
                "preview_id": ticket.id, "generation": ticket.generation,
                "account": ticket.context.account, "plan": ticket.context.plan,
                "market": ticket.context.market, "venue": ticket.context.venue,
                "session": ticket.context.session,
                "symbol": ticket.symbol, "side": ticket.side, "quantity_shares": ticket.quantity,
                "limit_price": ticket.limit, "notional": ticket.notional,
                "mode": "offline_paper", "broker_mutations": 0,
            }
            self._committed[ticket.id] = effect
            self._pending = None
            return {**effect, "duplicate": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        data = table(json.loads(args.fixture.read_bytes()), "fixture",
                     "schema origin context ttl_ms preview_at confirm_at request")
        choice(data["schema"], "fixture.schema", "steamer-paper-authority/v1")
        choice(data["origin"], "fixture.origin", "synthetic")
        gate = PaperAuthority(Context.read(data["context"]), data["ttl_ms"])
        ticket = gate.preview(data["request"], _time(data["preview_at"]))
        result = gate.confirm(ticket.id, ticket.context.operator, _time(data["confirm_at"]))
    except ProgramError as error:
        print(json.dumps({"status": "rejected", "diagnostics": [error.diagnostic()]}))
        return 3
    except (OSError, ValueError, TypeError) as error:
        parser.exit(2, f"paper-authority: {error}\n")
    print(json.dumps({"status": "authorized", **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
