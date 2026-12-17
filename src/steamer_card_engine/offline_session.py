"""Synthetic account selection and shared subscriptions for offline replay."""

from datetime import datetime
from typing import NamedTuple

from steamer_card_engine.card_program import ProgramError, choice, identifier, integer, table
from steamer_card_engine.taiwan_market import BOARD_LOT, INTRADAY_ODD_LOT, VENUES


class QuoteStream(NamedTuple):
    venue: str
    session: str
    symbol: str


def session_config(value: object) -> dict:
    config = table(value, "scenario.session_fixture", "account subscription_limit")
    identifier(config["account"], "scenario.session_fixture.account")
    integer(config["subscription_limit"], "scenario.session_fixture.subscription_limit", 0, 1000)
    return config


class OfflineQuoteSession:
    def __init__(self, config: dict, contracts: dict) -> None:
        self.account = config["account"]
        self.limit = config["subscription_limit"]
        self.contracts = contracts
        self.connected = False
        self.account_selected_at: datetime | None = None
        self.subscribed: dict[QuoteStream, datetime] = {}
        self.generation = 0

    def apply(self, event: dict, available: datetime) -> dict:
        action = choice(event.get("action"), "event.action",
                        "connect", "select_account", "subscribe", "disconnect")
        fields = {
            "connect": "outcome",
            "select_account": "account",
            "subscribe": "symbol venue session consumer",
            "disconnect": "",
        }
        table(event, "event", f"id kind at action {fields[action]}", "available_at")
        if action == "connect":
            outcome = choice(event["outcome"], "event.outcome",
                             "ok", "login_timeout", "credential_init_failed")
            if self.connected:
                raise ProgramError("SESSION_ALREADY_CONNECTED", "event.action",
                                   "Disconnect before connecting again")
            self.connected = outcome == "ok"
            if self.connected:
                self.generation += 1
            return {"state": "connected" if self.connected else "disconnected",
                    "outcome": outcome, "generation": self.generation}

        if action == "disconnect":
            self.connected = False
            self.account_selected_at = None
            return {"state": "disconnected", "generation": self.generation}

        if action == "select_account":
            account = identifier(event["account"], "event.account")
            if not self.connected or account != self.account:
                return {"state": "account_rejected", "account": account,
                        "reason": "account_mismatch" if self.connected else "not_connected"}
            restored = 0
            if self.account_selected_at is None:
                self.account_selected_at = available
                restored = len(self.subscribed)
            return {"state": "account_selected", "account": account,
                    "generation": self.generation, "restored_subscriptions": restored}

        return self._subscribe(event, available)

    def _subscribe(self, event: dict, available: datetime) -> dict:
        stream = QuoteStream(
            choice(event["venue"], "event.venue", *VENUES),
            choice(event["session"], "event.session", BOARD_LOT, INTRADAY_ODD_LOT),
            identifier(event["symbol"], "event.symbol"),
        )
        consumer = identifier(event["consumer"], "event.consumer")
        contract = self.contracts.get(stream.symbol)
        if self.account_selected_at is None:
            outcome = "account_not_selected"
        elif contract is None or contract.get("venue") != stream.venue:
            outcome = "stream_unsupported"
        elif stream in self.subscribed:
            outcome = "shared"
        elif len(self.subscribed) >= self.limit:
            outcome = "subscription_limit"
        else:
            self.subscribed[stream] = available
            outcome = "subscribed"
        return {"state": outcome, "consumer": consumer, "stream": stream._asdict(),
                "subscriptions_used": len(self.subscribed), "subscription_limit": self.limit}

    def quote_denial(self, stream: QuoteStream, recorded_at: datetime) -> str | None:
        if self.account_selected_at is None:
            return "account_not_selected"
        subscribed_at = self.subscribed.get(stream)
        if subscribed_at is None:
            return "stream_not_subscribed"
        if recorded_at < max(self.account_selected_at, subscribed_at):
            return "quote_from_previous_session"
        return None
