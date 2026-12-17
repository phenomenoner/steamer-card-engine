"""Deterministic local replay for compiled Taiwan board-lot cards."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

from steamer_card_engine.card_program import (
    MARKET, SESSION, ProgramError, choice, digest, identifier, integer, price, table,
)
from steamer_card_engine.offline_session import OfflineQuoteSession, QuoteStream, session_config
from steamer_card_engine.taiwan_market import (
    INTRADAY_ODD_LOT, VENUES, SessionPhase, session_phase, shares_per_unit, stock_tick,
)

PROFILE_SCHEMA = "steamer-offline-target/v1"
SCENARIO_SCHEMA = "steamer-offline-scenario/v1"
FILL_MODEL = "tw-board-lot-touch-next-v1"


def _date(value: Any, path: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise ProgramError("INVALID_DATE", path, "Expected an ISO trading date") from error


def _time(value: Any, path: str) -> time:
    try:
        stamp = time.fromisoformat(value)
        if stamp.tzinfo is None:
            return stamp
    except (ValueError, TypeError):
        pass
    raise ProgramError("INVALID_TIME", path, "Expected a local session time")


def _timestamp(value: Any, path: str) -> datetime:
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp
    except (ValueError, TypeError):
        pass
    raise ProgramError("INVALID_TIMESTAMP", path, "Expected an offset-aware timestamp")


def profile_data(value: Any) -> dict:
    profile = table(value, "target", "schema id market session timezone_offset_minutes "
                    "open close trade_dates lot_size max_quote_age_ms contracts", "capabilities")
    choice(profile["schema"], "target.schema", PROFILE_SCHEMA)
    identifier(profile["id"], "target.id")
    choice(profile["market"], "target.market", MARKET)
    choice(profile["session"], "target.session", SESSION)
    integer(profile["timezone_offset_minutes"], "target.timezone_offset_minutes", -720, 840)
    start, close = (_time(profile[key], f"target.{key}") for key in ("open", "close"))
    if start >= close:
        raise ProgramError("INVALID_SESSION", "target.close", "Close must follow open")
    dates = profile["trade_dates"]
    if not isinstance(dates, list) or not dates:
        raise ProgramError("INVALID_DATES", "target.trade_dates", "Expected known trading dates")
    for day in dates:
        _date(day, "target.trade_dates")
    integer(profile["lot_size"], "target.lot_size")
    integer(profile["max_quote_age_ms"], "target.max_quote_age_ms", 0, 86_400_000)
    if "capabilities" in profile:
        path = "target.capabilities"
        caps = table(profile["capabilities"], path,
                     "data_fields worst_case_quote_age_ms max_unique_streams")
        fields = caps["data_fields"]
        if not isinstance(fields, list):
            raise ProgramError("INVALID_DATA_FIELDS", f"{path}.data_fields", "Expected a list")
        for field in fields:
            identifier(field, f"{path}.data_fields")
        integer(caps["worst_case_quote_age_ms"], f"{path}.worst_case_quote_age_ms",
                0, 86_400_000)
        integer(caps["max_unique_streams"], f"{path}.max_unique_streams", 0, 1_000_000)
    if not isinstance(profile["contracts"], dict) or not profile["contracts"]:
        raise ProgramError("INVALID_CONTRACTS", "target.contracts", "Expected contract definitions")
    for symbol, contract in profile["contracts"].items():
        identifier(symbol, "target.contracts")
        path = f"target.contracts.{symbol}"
        spec = table(contract, path, "", "tick tick_rule venue")
        if ("tick" in spec) == ("tick_rule" in spec):
            raise ProgramError("INVALID_TICK_RULE", path, "Choose a fixed tick or a stock rule")
        if "venue" in spec:
            choice(spec["venue"], f"{path}.venue", *VENUES)
        if "tick" in spec:
            price(spec["tick"], f"{path}.tick")
        else:
            choice(spec["tick_rule"], f"{path}.tick_rule", "common_stock")
            choice(spec.get("venue"), f"{path}.venue", *VENUES)
            if profile["timezone_offset_minutes"] != 480 or profile["lot_size"] != 1000:
                raise ProgramError("INVALID_STOCK_PROFILE", path,
                                   "Common stock requires Taiwan time and 1,000 shares per lot")
    return profile


def check_target(artifact: dict, value: Any) -> dict:
    profile = profile_data(value)
    supported = profile["contracts"]
    days = [_date(day, "target.trade_dates") for day in profile["trade_dates"]]
    diagnostics = []
    caps = profile.get("capabilities")
    streams = set()
    for card in artifact["plan"]["cards"]:
        for rule in card["rules"]:
            path = f"cards.{card['id']}.rules.{rule['id']}"
            if caps is not None:
                feed = rule["input"]
                streams.add((profile["market"], profile["session"], feed["symbol"]))
                if "last_trade_price" not in caps["data_fields"]:
                    diagnostics.append(ProgramError(
                        "DATA_FIELD_UNAVAILABLE", f"{path}.input",
                        "Target declaration does not supply last_trade_price",
                    ).diagnostic())
                age_limit = min(feed["max_age_ms"], profile["max_quote_age_ms"])
                if caps["worst_case_quote_age_ms"] > age_limit:
                    diagnostics.append(ProgramError(
                        "QUOTE_AGE_UNSUPPORTED", f"{path}.input.max_age_ms",
                        f"Declared worst-case quote age {caps['worst_case_quote_age_ms']} ms "
                        f"exceeds effective limit {age_limit} ms",
                    ).diagnostic())
            for field in ("input", "intent"):
                if rule[field]["symbol"] not in supported:
                    diagnostics.append(
                        ProgramError("SYMBOL_UNSUPPORTED", f"{path}.{field}.symbol",
                                     "Target does not supply this symbol").diagnostic()
                    )
            order = rule["intent"]
            if contract := supported.get(order["symbol"]):
                value = Decimal(order["limit_price"])
                steps = (
                    (Decimal(contract["tick"]),) if "tick" in contract else
                    (stock_tick(value, contract["venue"], day) for day in days)
                )
                if any(value % step for step in steps):
                    diagnostics.append(
                        ProgramError("INVALID_PRICE_STEP", f"{path}.intent.limit_price",
                                     "Order price does not match the target tick").diagnostic()
                    )
    if caps is not None and len(streams) > caps["max_unique_streams"]:
        diagnostics.append(ProgramError(
            "STREAM_BUDGET_EXCEEDED", "target.capabilities.max_unique_streams",
            f"Plan needs {len(streams)} unique streams; target declares "
            f"{caps['max_unique_streams']}",
        ).diagnostic())
    return {
        "status": "incompatible" if diagnostics else "ok",
        "plan_id": artifact["plan_id"], "target_profile_hash": digest(profile),
        "target": profile["id"], "diagnostics": diagnostics,
    }


@dataclass(slots=True)
class Order:
    order_id: str
    card_id: str
    symbol: str
    side: str
    limit: Decimal
    remaining: int
    state: str = "working"

    @property
    def holds_reservation(self) -> bool:
        return self.state in {"working", "partially_filled", "unknown"}


class OfflineReplay:
    def __init__(self, artifact: dict, target: dict, scenario: dict) -> None:
        self.cards = artifact["plan"]["cards"]
        self.profile = target
        self.positions = dict(scenario["positions"])
        initial = scenario["cash"]
        self.cash = Decimal(price(initial, "scenario.cash")) if initial != "0" else Decimal(0)
        self.orders: dict[str, Order] = {}
        self.locked: set[str] = set()
        self.seen: dict[str, str] = {}
        self.trace: list[dict] = []
        self.last_clock: datetime | None = None
        self.day = _date(scenario["trade_date"], "scenario.trade_date")
        self.calendar = frozenset({self.day})
        self.quote_session = (
            OfflineQuoteSession(scenario["session_fixture"], target["contracts"])
            if "session_fixture" in scenario else None
        )
        self.tz = timezone(timedelta(minutes=target["timezone_offset_minutes"]))
        self.start, self.end = (_time(target[key], f"target.{key}") for key in ("open", "close"))

    def log(self, kind: str, event: dict, **details: Any) -> None:
        self.trace.append({"kind": kind, "event_id": event["id"], "at": event["at"], **details})

    def _reserved(self, side: str, symbol: str) -> tuple[int, Decimal]:
        holding = [order for order in self.orders.values()
                   if order.holds_reservation and order.side == side]
        if side == "sell":
            return sum(o.remaining for o in holding if o.symbol == symbol), Decimal(0)
        return 0, sum((o.limit * o.remaining for o in holding), Decimal(0))

    def _trigger(self, card: dict, rule: dict, event: dict) -> None:
        card_id = card["id"]
        self.locked.add(card_id)
        order = rule["intent"]
        count = order["lots"] * shares_per_unit(self.profile["session"], self.profile["lot_size"])
        side, symbol = order["side"], order["symbol"]
        limit = Decimal(order["limit_price"])
        order_id = "paper-" + digest([card_id, event["id"]])[:24]
        self.log("intent", event, card_id=card_id, rule_id=rule["id"], order_id=order_id,
                 symbol=symbol, quantity_shares=count, side=side, limit_price=str(limit))
        reserved, notional = self._reserved(side, symbol)
        if side == "sell":
            allowed = count <= self.positions.get(symbol, 0) - reserved
            reason = "insufficient_available_shares"
        else:
            allowed = count * limit <= self.cash - notional
            reason = "insufficient_available_cash"
        if not allowed:
            self.log("risk_denied", event, order_id=order_id, reason=reason)
            return
        self.orders[order_id] = Order(order_id, card_id, symbol, side, limit, count)
        self.log("paper_order", event, order_id=order_id, quantity_shares=count)

    def _match(self, event: dict, value: Decimal, volume: int) -> None:
        for order in self.orders.values():
            if (order.state not in {"working", "partially_filled"}
                    or order.symbol != event["symbol"]):
                continue
            if (order.side == "sell" and value < order.limit) or (
                order.side == "buy" and value > order.limit
            ):
                continue
            quantity = min(order.remaining, volume)
            if not quantity:
                continue
            volume -= quantity
            order.remaining -= quantity
            order.state = "partially_filled" if order.remaining else "filled"
            change = quantity if order.side == "buy" else -quantity
            self.positions[order.symbol] = self.positions.get(order.symbol, 0) + change
            self.cash -= change * order.limit
            self.log("paper_fill", event, order_id=order.order_id, quantity_shares=quantity,
                     remaining_shares=order.remaining, state=order.state, price=str(order.limit))

    def _quote(self, event: dict, recorded_at: datetime, available: datetime) -> None:
        table(event, "event", "id kind at symbol price match_kind",
              "available_at session venue quantity_shares quantity_units")
        symbol = identifier(event["symbol"], "event.symbol")
        value = Decimal(price(event["price"], "event.price"))
        session = choice(event.get("session", self.profile["session"]), "event.session",
                         SESSION, INTRADAY_ODD_LOT)
        venue = event.get("venue")
        if "venue" in event:
            choice(venue, "event.venue", *VENUES)
        if ("quantity_shares" in event) == ("quantity_units" in event):
            raise ProgramError("INVALID_QUOTE_QUANTITY", "event",
                               "Choose exactly one of quantity_shares and quantity_units")
        if "quantity_units" in event:
            multiplier = shares_per_unit(session, self.profile["lot_size"])
            volume = integer(event["quantity_units"], "event.quantity_units",
                             0, 1_000_000_000 // multiplier) * multiplier
        else:
            volume = integer(event["quantity_shares"], "event.quantity_shares", 0, 1_000_000_000)
        kind = choice(event["match_kind"], "event.match_kind", "regular_trade", "trial", "snapshot")
        contract = self.profile["contracts"].get(symbol, {})
        tagged = "session" in event or "venue" in event or "quantity_units" in event
        if (session != self.profile["session"] or (not contract and tagged)
                or ("venue" in contract and venue != contract["venue"])
                or ("tick_rule" in contract and "session" not in event)):
            self.log("ignored_quote", event, reason="wrong_market_stream")
            return
        if self.quote_session is not None:
            if venue is None or "session" not in event:
                self.log("ignored_quote", event, reason="unidentified_session_quote")
                return
            denied = self.quote_session.quote_denial(
                QuoteStream(venue, session, symbol), recorded_at,
            )
            if denied:
                self.log("ignored_quote", event, reason=denied)
                return
        local = available.astimezone(self.tz)
        quoted = recorded_at.astimezone(self.tz)
        if (kind != "regular_trade" or local.date() != self.day
                or not self.start <= local.time() < self.end
                or quoted.date() != self.day or not self.start <= quoted.time() < self.end):
            self.log("ignored_quote", event, reason="ineligible_session_or_match")
            return
        if "tick_rule" in contract:
            if any(session_phase(stamp, session, self.calendar) != SessionPhase.CONTINUOUS
                   for stamp in (local, quoted)):
                self.log("ignored_quote", event, reason="ineligible_session_or_match")
                return
            if value % stock_tick(value, contract["venue"], self.day):
                self.log("ignored_quote", event, reason="off_tick_quote")
                return
        age_ms = (available - recorded_at).total_seconds() * 1000
        if age_ms < 0:
            raise ProgramError("FUTURE_EVENT", "event.available_at", "Quote is not available yet")
        if age_ms > self.profile["max_quote_age_ms"]:
            self.log("ignored_quote", event, reason="stale_quote")
            return
        unit = shares_per_unit(session, self.profile["lot_size"])
        if "tick_rule" in contract and (not volume or volume % unit):
            self.log("ignored_quote", event, reason="invalid_trade_volume")
            return
        if self.quote_session is not None:
            if volume < unit:
                self.log("ignored_quote", event, reason="invalid_trade_volume")
                return
            self.log("ready_quote", event, symbol=symbol, age_ms=age_ms,
                     generation=self.quote_session.generation)
        # Quotes can fill existing orders; an order created by this quote waits for the next one.
        volume -= volume % unit
        self._match(event, value, volume)
        for card in self.cards:
            if card["id"] in self.locked:
                continue
            for rule in card["rules"]:
                feed = rule["input"]
                if feed["symbol"] != event["symbol"] or age_ms > feed["max_age_ms"]:
                    continue
                threshold = Decimal(rule["threshold"])
                ready = value >= threshold if rule["operator"] == "gte" else value <= threshold
                if ready:
                    self._trigger(card, rule, event)
                    break

    def _report(self, event: dict) -> None:
        table(event, "event", "id kind at order_id status", "available_at")
        status = choice(event["status"], "event.status", "unknown", "rejected", "canceled")
        order = self.orders.get(identifier(event["order_id"], "event.order_id"))
        if order is None or not order.holds_reservation:
            self.log("unmatched_report", event, order_id=event["order_id"])
            return
        order.state = status
        self.log("paper_report", event, order_id=order.order_id, status=status,
                 remaining_shares=order.remaining)

    def feed(self, event: Any) -> None:
        if not isinstance(event, dict):
            raise ProgramError("INVALID_EVENT", "event", "Expected an event table")
        key = identifier(event.get("id"), "event.id")
        if key in self.seen:
            if self.seen[key] != digest(event):
                raise ProgramError("CONFLICTING_EVENT", "event.id", "Event ID reused with new content")
            self.log("duplicate_event", event)
            return
        kind = choice(event.get("kind"), "event.kind", "quote", "report", "session")
        at = _timestamp(event.get("at"), "event.at")
        available = _timestamp(event.get("available_at", event["at"]), "event.available_at")
        if available < at or self.last_clock is not None and self.last_clock > available:
            raise ProgramError("INVALID_EVENT_ORDER", "event.available_at",
                               "Events must follow nondecreasing availability time")
        self.last_clock = available
        self.seen[key] = digest(event)
        if kind == "quote":
            self._quote(event, at, available)
        elif kind == "session":
            if self.quote_session is None:
                raise ProgramError("SESSION_FIXTURE_REQUIRED", "event.kind",
                                   "Session events require a synthetic session fixture")
            self.log("session", event, action=event.get("action"),
                     **self.quote_session.apply(event, available))
        else:
            self._report(event)


def scenario_data(value: Any, profile: dict) -> dict:
    scenario = table(value, "scenario", "schema id origin fill_model trade_date cash positions events",
                     "expected source_hash session_fixture")
    choice(scenario["schema"], "scenario.schema", SCENARIO_SCHEMA)
    identifier(scenario["id"], "scenario.id")
    origin = choice(scenario["origin"], "scenario.origin", "synthetic", "recorded_real")
    if origin == "recorded_real":
        source_hash = scenario.get("source_hash")
        if not isinstance(source_hash, str) or len(source_hash) != 64 or any(
            char not in "0123456789abcdef" for char in source_hash
        ):
            raise ProgramError("INVALID_SOURCE_HASH", "scenario.source_hash",
                               "Recordings require a SHA-256 source hash")
    choice(scenario["fill_model"], "scenario.fill_model", FILL_MODEL)
    if scenario["trade_date"] not in profile["trade_dates"]:
        raise ProgramError("CLOSED_SESSION", "scenario.trade_date", "Date is not in the target calendar")
    if not isinstance(scenario["events"], list) or not scenario["events"]:
        raise ProgramError("INVALID_EVENTS", "scenario.events", "Expected a non-empty event list")
    if "session_fixture" in scenario:
        session_config(scenario["session_fixture"])
    if not isinstance(scenario["positions"], dict):
        raise ProgramError("INVALID_POSITIONS", "scenario.positions", "Expected positions by symbol")
    for symbol, count in scenario["positions"].items():
        if symbol not in profile["contracts"]:
            raise ProgramError("UNKNOWN_POSITION", "scenario.positions", "Unknown contract")
        integer(count, f"scenario.positions.{symbol}", 0, 1_000_000_000)
    expected = scenario.get("expected", {})
    if not isinstance(expected, dict):
        raise ProgramError("INVALID_EXPECTATION", "scenario.expected", "Expected counts by event kind")
    for name, count in expected.items():
        integer(count, f"scenario.expected.{name}", 0)
    return scenario


def replay_result(artifact: dict, capability: dict, scenario: dict, replay: OfflineReplay,
                  *, paused: bool = False) -> dict:
    counts = dict(Counter(event["kind"] for event in replay.trace))
    failures = [
        {"kind": key, "expected": count, "actual": counts.get(key, 0)}
        for key, count in sorted(scenario.get("expected", {}).items())
        if not paused and counts.get(key, 0) != count
    ]
    return {
        "status": "paused" if paused else "scenario_failed" if failures else "ok",
        "mode": "offline_paper", "origin": scenario["origin"],
        "source_hash": scenario.get("source_hash"),
        "plan_id": artifact["plan_id"], "scenario_id": scenario["id"],
        "scenario_hash": digest(scenario), "target_profile_hash": capability["target_profile_hash"],
        "fill_model": FILL_MODEL, "broker_mutations": 0, "diagnostics": [],
        "counts": counts, "failures": failures, "positions": replay.positions,
        "cash": format(replay.cash, "f"), "trace": replay.trace,
        "orders": [
            {"order_id": order.order_id, "card_id": order.card_id, "symbol": order.symbol,
             "side": order.side, "limit_price": format(order.limit, "f"),
             "remaining_shares": order.remaining, "state": order.state}
            for order in replay.orders.values()
        ],
    }


def evaluate(artifact: dict, target: Any, value: Any) -> dict:
    profile = profile_data(target)
    capability = check_target(artifact, profile)
    if capability["diagnostics"]:
        return capability
    scenario = scenario_data(value, profile)
    replay = OfflineReplay(artifact, profile, scenario)
    for event in scenario["events"]:
        replay.feed(event)
    return replay_result(artifact, capability, scenario, replay)
