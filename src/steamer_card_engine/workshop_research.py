"""Bounded offline OHLC proxy for workshop selection and touch cards."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .card_program import ProgramError, digest, identifier, table
from .selection_alert import select_pool
from .workshop_plan import PLAN_SCHEMA, PAPER_SCOPE, pool_symbols


def _error(path, message):
    raise ProgramError("INVALID_RESEARCH_INPUT", path, message)


def _time(value, path):
    try:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value.utcoffset() is None:
            raise ValueError()
        return value
    except (AttributeError, TypeError, ValueError):
        _error(path, "Expected an offset-aware timestamp")


def _decimal(value, path, *, positive=False):
    try:
        if not isinstance(value, str) or len(value) > 32:
            raise ValueError()
        amount = Decimal(value)
        if not amount.is_finite() or amount < 0 or amount > 10**12 or (positive and not amount):
            raise ValueError()
        return amount
    except (InvalidOperation, ValueError):
        _error(path, "Expected a bounded nonnegative decimal string")


def evaluate_bars(compiled: dict, document: dict) -> dict:
    """Evaluate one pool -> touch graph, with independent outcomes per selected symbol.

    Input uses selection observations and per-symbol chronological bars; the model
    does not infer trades from intrabar highs or claim tick-replay equivalence.
    """
    if not isinstance(compiled, dict) or set(compiled) != {"schema", "plan_id", "plan"} or compiled.get("schema") != PLAN_SCHEMA or compiled.get("plan_id") != digest({"schema": PLAN_SCHEMA, "plan": compiled.get("plan")}):
        raise ProgramError("INVALID_PLAN", "compiled", "Expected an intact compiled workshop plan")
    plan = compiled["plan"]
    cards = plan.get("cards", []) if isinstance(plan, dict) else []
    if (plan.get("scope") != PAPER_SCOPE or not isinstance(cards, list) or
            len(cards) not in (2, 3) or any(not isinstance(c, dict) for c in cards)):
        raise ProgramError("UNSUPPORTED_RESEARCH_PLAN", "compiled.plan", "Requires one selection and one touch card")
    pool_cards = [c for c in cards if c.get("card") in ("liquidity", "watchlist")]
    touch_cards = [c for c in cards if c.get("card") == "touch"]
    journal = [c for c in cards if c.get("card") == "journal"]
    if len(pool_cards) != 1 or len(touch_cards) != 1 or len(journal) != len(cards) - 2:
        raise ProgramError("UNSUPPORTED_RESEARCH_PLAN", "compiled.plan.cards", "Only liquidity/watchlist, touch and optional journal are supported")
    pool, touch = pool_cards[0], touch_cards[0]
    wires = plan.get("connections", [])
    required = {"from": {"card": pool["id"], "port": "pool"}, "to": {"card": touch["id"], "port": "pool"}, "type": "PoolSnapshot"}
    journal_wires = [w for w in wires if w.get("to") == {"card": journal[0]["id"], "port": "upstream"}] if journal else []
    if required not in wires or len(wires) != 1 + len(journal) or (journal and (len(journal_wires) != 1 or journal_wires[0].get("type") != "StageReceipt" or journal_wires[0].get("from") not in [{"card": pool["id"], "port": "receipt"}, {"card": touch["id"], "port": "receipt"}])):
        raise ProgramError("UNSUPPORTED_RESEARCH_PLAN", "compiled.plan.connections", "Unsupported ports or connections")
    data = table(document, "document", "schema as_of selection assumptions bars")
    if data["schema"] != "steamer-workshop-ohlc-input/v1":
        _error("document.schema", "Unsupported OHLC input")
    cutoff = _time(data["as_of"], "document.as_of")
    selection = table(data["selection"], "document.selection", "as_of expires_at symbols observations")
    selected_at = _time(selection["as_of"], "document.selection.as_of")
    if selected_at > cutoff:
        _error("document.selection.as_of", "Selection exceeds cutoff")
    assumptions = table(data["assumptions"], "document.assumptions", "fill_policy fee_bps buy_tax_bps slippage_bps shares_per_lot")
    if assumptions["fill_policy"] != "next_open_market":
        _error("document.assumptions.fill_policy", "Expected next_open_market")
    fee, tax, slip = [_decimal(assumptions[k], "document.assumptions." + k) for k in ("fee_bps", "buy_tax_bps", "slippage_bps")]
    if max(fee, tax, slip) > 10000 or type(assumptions["shares_per_lot"]) is not int or not 1 <= assumptions["shares_per_lot"] <= 1000000:
        _error("document.assumptions", "Invalid rates or shares per lot")
    params = pool["values"]
    selection_spec = {**selection, "version": "workshop-ohlc-v1", "mode": "fixed" if pool["card"] == "watchlist" else "ranked", "top_n": int(params["count"])}
    if pool["card"] == "liquidity":
        selection_spec["min_price"] = params["min"]
    selected = select_pool(selection_spec)
    selected["symbols"] = selected["symbols"][:int(params["count"])]
    if not isinstance(data["bars"], dict) or len(data["bars"]) > 256:
        _error("document.bars", "Expected symbol-to-bars mapping")
    universe = selection["symbols"]
    for symbol in data["bars"]:
        identifier(symbol, "document.bars.symbol")
        if symbol not in universe:
            _error("document.bars", "Bar symbol is outside the declared universe")
    parsed = {}
    for symbol, rows in data["bars"].items():
        if not isinstance(rows, list) or len(rows) > 10000:
            _error("document.bars." + symbol, "Expected bounded list of bars")
        previous_end = None
        parsed[symbol] = []
        for index, raw in enumerate(rows):
            path = f"document.bars.{symbol}.{index}"
            bar = table(raw, path, "start end available_at open high low close available_lots")
            start, end, available = [_time(bar[k], path + "." + k) for k in ("start", "end", "available_at")]
            if start >= end or end > available or available > cutoff or (previous_end is not None and start < previous_end):
                _error(path, "Invalid ordering, availability or cutoff")
            previous_end = end
            prices = [bar[k] for k in ("open", "high", "low", "close")]
            if all(v is None for v in prices):
                if bar["available_lots"] is not None:
                    _error(path, "Missing bar must have unknown quantity")
                values = None
            else:
                if any(v is None for v in prices):
                    _error(path, "Partial OHLC bar")
                values = [_decimal(v, path, positive=True) for v in prices]
                o, h, lo, c = values
                if h < max(o, lo, c) or lo > min(o, h, c) or type(bar["available_lots"]) is not int or not 0 <= bar["available_lots"] <= 1000000000:
                    _error(path, "Invalid OHLC range or available lots")
            parsed[symbol].append((bar, start, end, available, values))
    threshold = Decimal(touch["values"]["price"])
    lots = int(touch["values"]["lots"])
    results = []
    for symbol in selected["symbols"]:
        rows = parsed.get(symbol, [])
        result = {"symbol": symbol, "status": "no_bars" if not rows else "no_signal"}
        for i, (bar, start, end, available, values) in enumerate(rows):
            if available < selected_at:
                continue
            # A close must be observed while this pool is valid.
            if available >= _time(selection["expires_at"], "document.selection.expires_at"):
                result["status"] = "pool_expired"
                break
            pool_symbols(selected, bar["available_at"], "selection")
            if values is None:
                result.update(status="missing_bar", at=bar["start"])
                break
            if values[3] < threshold:
                continue
            result.update(status="no_next_bar", decision_at=bar["available_at"], signal_close=bar["close"])
            if i + 1 == len(rows):
                break
            next_bar, next_start, _, _, next_values = rows[i + 1]
            if next_start < available:
                result["status"] = "data_not_available_before_next_open"
                break
            if next_values is None:
                result["status"] = "missing_next_bar"
                break
            qty = min(lots, next_bar["available_lots"])
            if not qty:
                result["status"] = "no_liquidity"
                break
            execution = next_values[0] * (Decimal(1) + slip / 10000)
            gross = execution * qty * assumptions["shares_per_lot"]
            result.update(status="filled" if qty == lots else "partial_fill", fill_at=next_bar["start"],
                          filled_lots=qty, unfilled_lots=lots - qty, fill_price=str(execution),
                          gross_twd=str(gross), fee_twd=str(gross * fee / 10000),
                          buy_tax_twd=str(gross * tax / 10000))
            break
        results.append(result)
    report = {"schema": "steamer-workshop-ohlc-report/v1", "plan_id": compiled["plan_id"],
              "input_fingerprint": digest(document), "selection": selected,
              "assumptions": deepcopy(assumptions), "results": results,
              "limitations": ["Close >= threshold is an OHLC proxy, not a tick touch.",
                              "Next-open market fill with explicit liquidity is simulated, not a broker order.",
                              "Independent outcomes per symbol; no shared cash, exit or P&L."]}
    return {**report, "report_fingerprint": digest(report)}


def demo_bars() -> dict:
    """Return a fresh, private-data-free synthetic input for either pool card."""
    start, expiry = "2026-12-09T08:45:00+08:00", "2026-12-09T13:30:00+08:00"
    def field(value):
        return {"value": value, "observed_at": start, "available_at": start, "expires_at": expiry}
    def bar(start_time, end_time, opening, high, low, close, lots):
        return {"start": f"2026-12-09T{start_time}+08:00", "end": f"2026-12-09T{end_time}+08:00", "available_at": f"2026-12-09T{end_time}+08:00", "open": opening, "high": high, "low": low, "close": close, "available_lots": lots}
    return {"schema": "steamer-workshop-ohlc-input/v1", "as_of": expiry,
            "selection": {"as_of": start, "expires_at": expiry, "symbols": ["DEMO-A", "DEMO-B"],
                          "observations": [{"symbol": "DEMO-A", "fields": {"price": field("100"), "volume": field("3100")}}, {"symbol": "DEMO-B", "fields": {"price": field("70"), "volume": field("2100")}}]},
            "assumptions": {"fill_policy": "next_open_market", "fee_bps": "14.25", "buy_tax_bps": "0", "slippage_bps": "5", "shares_per_lot": 1000},
            "bars": {"DEMO-A": [bar("09:00:00", "09:01:00", "100", "103", "99", "102", 3), bar("09:01:00", "09:02:00", "103", "104", "102", "103", 2)],
                     "DEMO-B": [bar("09:00:00", "09:01:00", "70", "71", "69", "70", 3), bar("09:01:00", "09:02:00", "70", "71", "69", "70", 2)]}}
