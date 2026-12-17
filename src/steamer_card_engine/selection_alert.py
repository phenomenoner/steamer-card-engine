"""Synthetic offline selection, pool updates and alert evaluation; no broker calls."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from .card_program import ProgramError, identifier, table
from . import deck_composition
from .deck_composition import _time, _unique_object

SCHEMA = "steamer-selection-alert/v1"


def _array(value, path):
    if not isinstance(value, list):
        raise ProgramError("EXPECTED_ARRAY", path, "Expected an array")
    return value


def _number(value, path):
    try:
        if not isinstance(value, str):
            raise ValueError
        result = Decimal(value)
        if not result.is_finite() or result < 0:
            raise ValueError
        return result
    except (ValueError, InvalidOperation) as exc:
        raise ProgramError("INVALID_NUMBER", path, "Expected a non-negative decimal string") from exc


def _nonnegative_int(value, path):
    if type(value) is not int or value < 0:
        raise ProgramError("INVALID_INTEGER", path, "Expected a non-negative integer")
    return value


def select_pool(spec):
    """Build a pool using only observations available at its selection time."""
    spec = table(spec, "selection", "version as_of expires_at mode symbols observations", "min_volume min_price max_price industries top_n")
    version = identifier(spec["version"], "selection.version")
    as_of = _time(spec["as_of"], "selection.as_of")
    expires = _time(spec["expires_at"], "selection.expires_at")
    if expires <= as_of:
        raise ProgramError("INVALID_INTERVAL", "selection.expires_at", "Expiry must follow selection time")
    mode = spec["mode"]
    if mode not in ("fixed", "ranked"):
        raise ProgramError("UNSUPPORTED_VALUE", "selection.mode", "Expected fixed or ranked")
    symbols = _array(spec["symbols"], "selection.symbols")
    for index, symbol in enumerate(symbols):
        identifier(symbol, f"selection.symbols[{index}]")
    if len(set(symbols)) != len(symbols):
        raise ProgramError("DUPLICATE_SYMBOL", "selection.symbols", "Symbols must be unique")
    observations = _array(spec["observations"], "selection.observations")
    by_symbol = {}
    for index, record in enumerate(observations):
        path = f"selection.observations[{index}]"
        record = table(record, path, "symbol fields")
        symbol = identifier(record["symbol"], f"{path}.symbol")
        if symbol in by_symbol:
            raise ProgramError("DUPLICATE_SYMBOL", f"{path}.symbol", "Observation symbol duplicated")
        fields = table(record["fields"], f"{path}.fields", "", "volume price industry")
        by_symbol[symbol] = fields
    minimum = _number(spec.get("min_volume", "0"), "selection.min_volume")
    min_price = _number(spec.get("min_price", "0"), "selection.min_price")
    max_price = _number(spec.get("max_price", "999999999999"), "selection.max_price")
    industries = _array(spec.get("industries", []), "selection.industries")
    for i, industry in enumerate(industries):
        identifier(industry, f"selection.industries[{i}]")
    top_n = _nonnegative_int(spec.get("top_n", len(symbols)), "selection.top_n")
    if min_price > max_price:
        raise ProgramError("INVALID_RANGE", "selection.min_price", "Minimum exceeds maximum")
    selected, excluded = [], []
    for symbol in symbols:
        if mode == "fixed":
            selected.append((symbol, None))
            continue
        fields = by_symbol.get(symbol, {})
        needed = ["volume"] + (["price"] if "min_price" in spec or "max_price" in spec else []) + (["industry"] if industries else [])
        values, reason = {}, None
        for key in needed:
            if key not in fields:
                reason = f"missing_{key}"
                break
            field = table(fields[key], f"selection.observations.{symbol}.fields.{key}", "value observed_at available_at expires_at")
            observed = _time(field["observed_at"], f"selection.observations.{symbol}.fields.{key}.observed_at")
            available = _time(field["available_at"], f"selection.observations.{symbol}.fields.{key}.available_at")
            expiry = _time(field["expires_at"], f"selection.observations.{symbol}.fields.{key}.expires_at")
            if available < observed or expiry <= available:
                raise ProgramError("INVALID_INTERVAL", f"selection.observations.{symbol}.fields.{key}", "Expected observed <= available < expiry")
            if as_of < available:
                reason = f"not_yet_available_{key}"
                break
            if as_of >= expiry:
                reason = f"expired_{key}"
                break
            values[key] = identifier(field["value"], f"selection.observations.{symbol}.fields.{key}.value") if key == "industry" else _number(field["value"], f"selection.observations.{symbol}.fields.{key}.value")
        if reason:
            excluded.append({"symbol": symbol, "reason": reason})
        elif values["volume"] < minimum or ("price" in values and not min_price <= values["price"] <= max_price) or (industries and values["industry"] not in industries):
            excluded.append({"symbol": symbol, "reason": "filter_mismatch"})
        else:
            selected.append((symbol, values["volume"]))
    if mode == "ranked":
        selected.sort(key=lambda pair: (-pair[1], pair[0]))
        selected = selected[:top_n]
    return {"version": version, "as_of": spec["as_of"], "expires_at": spec["expires_at"], "symbols": [s for s, _ in selected], "excluded": excluded}



def _default_deck():
    scope = {"market": "TW", "session": "TW_REGULAR_BOARD_LOT", "frequency": "daily"}
    port = {"name": "universe", "type": "PoolSnapshot", "scope": scope}
    return {"schema": deck_composition.SCHEMA, "fixture_time": "",
            "cards": [
                {"id": "select", "kind": "selection", "inputs": [], "outputs": [
                    {"name": "pool", "type": "PoolSnapshot", "scope": scope}]},
                {"id": "alert", "kind": "alert", "inputs": [port], "outputs": []},
                {"id": "trade", "kind": "trade", "inputs": [port], "outputs": []}],
            "connections": [
                {"from": {"card": "select", "port": "pool"},
                 "to": {"card": role, "port": "universe"}}
                for role in ("alert", "trade")]}


def _bind_snapshot(snapshot, at, template):
    """Inject one generated snapshot into a typed graph and verify both consumers."""
    deck = deepcopy(template)
    if not isinstance(deck, dict):
        raise ProgramError("EXPECTED_TABLE", "fixture.deck", "Expected a deck object")
    deck["fixture_time"] = at
    cards = deck.get("cards", [])
    if isinstance(cards, list):
        for card in cards:
            if isinstance(card, dict) and card.get("id") == "select":
                outputs = card.get("outputs", [])
                if isinstance(outputs, list):
                    for port in outputs:
                        if isinstance(port, dict) and port.get("name") == "pool":
                            port["snapshot"] = {"id": snapshot["version"],
                                                "generated_at": snapshot["as_of"],
                                                "expires_at": snapshot["expires_at"]}
    result = deck_composition.preflight(deck)
    expected = {("select", "pool", "alert", "universe"),
                ("select", "pool", "trade", "universe")}
    actual = {(b["from"]["card"], b["from"]["port"], b["to"]["card"], b["to"]["port"])
              for b in result["bindings"] if b["type"] == "PoolSnapshot"
              and b.get("snapshot_id") == snapshot["version"]}
    kinds = {c["id"]: c["kind"] for c in deck["cards"]}
    if not expected <= actual or any(kinds.get(role) != role for role in ("alert", "trade")):
        raise ProgramError("REQUIRED_BINDING", "fixture.deck.connections",
                           "Both alert and trade must consume the selected snapshot")
    return result


def _held_state(positions, orders, snapshot):
    symbols = set(snapshot["symbols"])
    return {"positions": [{"symbol": symbol, "state": "held_unchanged",
                           "in_pool": symbol in symbols} for symbol in positions],
            "orders": [{"index": i, "state": "held_unchanged",
                        "in_pool": order.get("symbol") in symbols if isinstance(order, dict) else None}
                       for i, order in enumerate(orders)]}


def run_fixture(document):
    doc = table(document, "fixture", "schema selections events positions orders cooldown_seconds max_quote_age_seconds price_threshold volume_threshold", "deck")
    if doc["schema"] != SCHEMA:
        raise ProgramError("UNSUPPORTED_SCHEMA", "fixture.schema", f"Expected {SCHEMA}")
    selections = {}
    for item in _array(doc["selections"], "fixture.selections"):
        snapshot = select_pool(item)
        if snapshot["version"] in selections:
            raise ProgramError("DUPLICATE_VERSION", "fixture.selections", "Snapshot version duplicated")
        selections[snapshot["version"]] = snapshot
    positions = doc["positions"]
    if not isinstance(positions, dict) or not isinstance(doc["orders"], list):
        raise ProgramError("INVALID_LEDGER", "fixture", "Expected positions object and orders array")
    cooldown = _nonnegative_int(doc["cooldown_seconds"], "fixture.cooldown_seconds")
    max_age = _nonnegative_int(doc["max_quote_age_seconds"], "fixture.max_quote_age_seconds")
    price = _number(doc["price_threshold"], "fixture.price_threshold")
    volume = _number(doc["volume_threshold"], "fixture.volume_threshold")
    deck_template = doc.get("deck", _default_deck())
    current, previous_time, seen, last_alert = None, None, set(), {}
    trace, alerts, intents = [], [], []
    for i, event in enumerate(_array(doc["events"], "fixture.events")):
        path = f"fixture.events[{i}]"
        if not isinstance(event, dict):
            raise ProgramError("EXPECTED_TABLE", path, "Expected an object")
        kind = event.get("kind")
        identifier(event.get("id"), f"{path}.id")
        now = _time(event.get("at"), f"{path}.at")
        if previous_time is not None and now < previous_time:
            raise ProgramError("OUT_OF_ORDER", f"{path}.at", "Events must be chronological")
        previous_time = now
        if event["id"] in seen:
            trace.append({"id": event["id"], "status": "duplicate"})
            continue
        seen.add(event["id"])
        if kind == "pool_update":
            event = table(event, path, "id kind at version")
            version = identifier(event["version"], f"{path}.version")
            if version not in selections:
                raise ProgramError("UNKNOWN_VERSION", f"{path}.version", "Unknown pool version")
            candidate = selections[version]
            if now < _time(candidate["as_of"], "snapshot.as_of"):
                raise ProgramError("FUTURE_SNAPSHOT", f"{path}.version", "Snapshot is not available")
            try:
                wiring = _bind_snapshot(candidate, event["at"], deck_template)
            except ProgramError as exc:
                if exc.code != "EXPIRED_SNAPSHOT":
                    raise
                current = candidate
                trace.append({"id": event["id"], "status": "expired_snapshot", "version": version,
                              "diagnostic": exc.diagnostic(),
                              "held": _held_state(positions, doc["orders"], candidate)})
                continue
            current = candidate
            trace.append({"id": event["id"], "status": "empty_pool" if not current["symbols"] else "pool_updated", "version": version,
                          "consumers": {"alert": {"version": version, "symbols": current["symbols"][:]}, "trade": {"version": version, "symbols": current["symbols"][:]}},
                          "deck_preflight": wiring,
                          "held": _held_state(positions, doc["orders"], candidate)})
            continue
        if kind not in ("quote", "entry", "risk"):
            raise ProgramError("UNSUPPORTED_VALUE", f"{path}.kind", "Expected pool_update, quote, entry or risk")
        event = table(event, path, "id kind at symbol", "observed_at available_at price volume reason")
        symbol = identifier(event["symbol"], f"{path}.symbol")
        status = None
        if kind != "risk":
            if current is None:
                status = "missing_snapshot"
            elif now >= _time(current["expires_at"], "snapshot.expires_at"):
                status = "expired_snapshot"
            elif not current["symbols"]:
                status = "empty_pool"
            elif symbol not in current["symbols"]:
                status = "outside_pool"
        if status is None and kind == "entry":
            intents.append({"symbol": symbol, "pool_version": current["version"], "source_event": event["id"], "kind": "simulated_entry"})
            status = "simulated_intent"
        elif status is None and kind == "quote":
            observed = _time(event.get("observed_at"), f"{path}.observed_at")
            available = _time(event.get("available_at"), f"{path}.available_at")
            if observed > available or available > now or observed > now:
                status = "unavailable_quote"
            elif now - observed > timedelta(seconds=max_age):
                status = "stale_quote"
            else:
                quote_price = _number(event.get("price"), f"{path}.price")
                quote_volume = _number(event.get("volume"), f"{path}.volume")
                status = "alert_candidate" if quote_price >= price and quote_volume >= volume else "condition_false"
        elif status is None and kind == "risk":
            identifier(event.get("reason"), f"{path}.reason")
            status = "alert_candidate"
        if status == "alert_candidate":
            reason = event.get("reason", "price_volume_breakout") if kind == "risk" else "price_volume_breakout"
            key = (kind, symbol, reason)
            if key in last_alert and now - last_alert[key] < timedelta(seconds=cooldown):
                status = "cooldown"
            else:
                last_alert[key] = now
                alerts.append({"event_id": event["id"], "symbol": symbol, "reason": reason, "at": event["at"], "pool_version": current["version"] if kind == "quote" else None})
                status = "alerted"
        trace.append({"id": event["id"], "status": status})
    return {"schema_version": "1", "phase": "selection_alert_fixture", "status": "ok", "snapshots": list(selections.values()), "trace": trace, "alerts": alerts, "simulated_intents": intents, "positions": positions, "orders": doc["orders"], "broker_mutations": 0}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("file", type=Path)
    try:
        args = parser.parse_args(argv)
        document = json.loads(args.file.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object,
                              parse_constant=lambda x: (_ for _ in ()).throw(ValueError(f"Invalid constant: {x}")))
        result, code = run_fixture(document), 0
    except ProgramError as exc:
        result, code = {"status": "invalid", "diagnostics": [exc.diagnostic()]}, 3
    except (OSError, UnicodeError, ValueError) as exc:
        result, code = {"status": "input_error", "diagnostics": [{"code": "INPUT_ERROR", "message": str(exc)}]}, 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
