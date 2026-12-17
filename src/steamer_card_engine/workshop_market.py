"""Small, offline, Taiwan-local market view for workshop replay frames.

Clocks are wall-clock offsets within one replay day, interpreted as UTC+08:00.
This view does not supply fill liquidity or manage market subscriptions.
"""

from copy import deepcopy
from datetime import time
from decimal import Decimal, InvalidOperation
import re


_CLOCK = re.compile(r"\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?\Z")


def _seconds(value: str) -> Decimal:
    if not isinstance(value, str) or not _CLOCK.fullmatch(value):
        raise ValueError("expected a Taiwan-local clock HH:MM[:SS[.ffffff]]")
    try:
        clock = time.fromisoformat(value)
    except ValueError as error:
        raise ValueError("invalid Taiwan-local clock") from error
    return Decimal(clock.hour * 3600 + clock.minute * 60 + clock.second) + (
        Decimal(clock.microsecond) / 1_000_000
    )


def _price(value, *, zero=False):
    if isinstance(value, bool):
        return False
    try:
        parsed = Decimal(str(value))
        return parsed.is_finite() and (parsed >= 0 if zero else parsed > 0)
    except (InvalidOperation, ValueError):
        return False


def _quantity(value):
    return type(value) is int and value >= 0


def _quote(value):
    if not isinstance(value, dict) or not _price(value.get("price")) or not _quantity(value.get("lots")):
        return None
    result = deepcopy(value)
    if "bid" in result:
        if result["bid"] is not None and not _price(result["bid"], zero=True):
            return None
        if result["bid"] is not None and Decimal(str(result["bid"])) == 0:
            result["bid"] = None
    if "bidLots" in result and not _quantity(result["bidLots"]):
        return None
    return result


def _book(value):
    if not isinstance(value, dict):
        return None
    result = deepcopy(value)
    for side in ("bid", "ask"):
        price = result.get(side)
        if price is not None and not _price(price, zero=True):
            return None
        if price is not None and Decimal(str(price)) == 0:
            result[side] = None
        else:
            result[side] = price
    for key in ("bids", "asks"):
        if key in result and (not isinstance(result[key], list) or
                              any(not _quantity(item) for item in result[key])):
            return None
    if "bidLots" in result and not _quantity(result["bidLots"]):
        return None
    return result


class WorkshopMarket:
    """Retain per-symbol observations, expiring each independently.

    A generation increase or reset invalidates both streams. Older clocks and
    lower generations are ignored. Quotes with zero lots are observations,
    not evidence of executable volume. Trial frames are excluded.
    """

    def __init__(self, max_age_seconds: int = 120):
        if type(max_age_seconds) is not int or max_age_seconds < 0:
            raise ValueError("max_age_seconds must be a nonnegative integer")
        self.max_age_seconds = max_age_seconds
        self._quotes = {}
        self._books = {}
        self._generation = None
        self._last_at = None

    def snapshot(self) -> dict:
        def rows(stream):
            return {symbol: [str(at), deepcopy(value)] for symbol, (at, value) in stream.items()}

        return {"quotes": rows(self._quotes), "books": rows(self._books),
                "generation": self._generation, "last_at": str(self._last_at) if self._last_at is not None else None}

    @classmethod
    def restore(cls, snapshot: dict):
        market = cls()
        market._last_at = Decimal(snapshot["last_at"]) if snapshot["last_at"] is not None else None
        market._generation = snapshot["generation"]
        market._quotes = {key: (Decimal(at), deepcopy(value)) for key, (at, value) in snapshot["quotes"].items()}
        market._books = {key: (Decimal(at), deepcopy(value)) for key, (at, value) in snapshot["books"].items()}
        return market

    def feed(self, frame: dict) -> dict:
        accepted = {"quotes": {}, "books": {}, "reset": False}
        at = _seconds(frame["at"])
        generation = frame.get("generation")
        if generation is not None and (type(generation) is not int or generation < 0):
            return accepted
        if self._last_at is not None and at < self._last_at:
            return accepted
        if generation is not None and self._generation is not None and generation < self._generation:
            return accepted
        if (frame.get("kind") == "reset" or
                generation is not None and self._generation is not None and generation > self._generation):
            accepted["reset"] = True
            self._quotes.clear()
            self._books.clear()
        if generation is not None:
            self._generation = generation
        self._last_at = at
        if frame.get("trial") is True:
            return accepted
        for key, target, normalise in (("quotes", self._quotes, _quote), ("books", self._books, _book)):
            values = frame.get(key, {})
            if not isinstance(values, dict):
                continue
            for symbol, value in values.items():
                if not isinstance(symbol, str) or not symbol:
                    continue
                valid = normalise(value)
                if valid is None:
                    target.pop(symbol, None)
                else:
                    target[symbol] = (at, valid)
                    accepted[key][symbol] = deepcopy(valid)
        return accepted

    def _state(self, target, symbol, at):
        row = target.get(symbol)
        if row is None or row[0] > at:
            return "missing"
        return "current" if at - row[0] <= self.max_age_seconds else "stale"

    def _current(self, target, at):
        stamp = _seconds(at)
        return {symbol: deepcopy(row[1]) for symbol, row in target.items()
                if self._state(target, symbol, stamp) == "current"}

    def quotes(self, at: str) -> dict:
        return self._current(self._quotes, at)

    def books(self, at: str) -> dict:
        return self._current(self._books, at)

    def coverage(self, at: str, symbols) -> dict:
        """Return independent quote and book freshness for the requested symbols."""
        stamp = _seconds(at)
        return {symbol: {"quote": self._state(self._quotes, symbol, stamp),
                         "book": self._state(self._books, symbol, stamp)}
                for symbol in symbols}
