"""Per-instrument challenges on the existing simulated SuperPy quote clock."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from .card_program import digest
from .taiwan_market import stock_tick

# A closed-bar entry with a partial-fill child needs nine distinct paths.
# Keep a separate bound from the manual probe count.
MAX_CASES = 10


@dataclass(frozen=True)
class Trade:
    at: str
    price: Decimal
    volume: int | None = None
    symbol: str = "DEMO-A"
    odd: bool = False


@dataclass(frozen=True)
class Order:
    side: str
    lots: int
    filled: int
    at: str

    @property
    def status(self):
        return "filled" if self.filled == self.lots else "canceled"


@dataclass(frozen=True)
class Case:
    name: str
    trades: tuple[Trade, ...]
    orders: tuple[Order, ...]
    branch: str | None = None
    armed: tuple[Decimal, Decimal, Decimal] | None = None
    activated: str | None = None
    # Ordered changes to the position. These are independently authored expectations.
    fills: tuple[tuple[str, str, int], ...] | None = None

    target: str = "DEMO-A"
    # A cross-instrument entry must observe one symbol and trade only the target.
    signal: tuple[str, str, str | None] | None = None
    # Day-qualified times are mandatory on multi-day orders. No expectations
    # below are used to drive the engine or to identify a common market path.
    limits: tuple[Decimal, ...] | None = None
    observations: dict = field(default_factory=dict)
    previous_volume: tuple[tuple[str, int], ...] = ()

    @property
    def path(self):
        return self.trades, self.previous_volume


def ticks(frame):
    return [
        row
        for row in frame.get("SWQuote", ())
        if row["exchange"] in ("TWSE", "OTC")
        and row["data_type"] == 2
        and not row["simtrade"]
        and row["volume"] > 0
    ]


def tape(base, case):
    """Overlay addressed prints only. Never carry a price or total across sessions."""
    frames = deepcopy(base.frames)
    steps = {}
    for step in case.trades:
        day, _, at = step.at.rpartition(" ")
        steps[day or base.date, at, step.symbol, step.odd] = step
    if len(steps) != len(case.trades):
        raise ValueError("duplicate synthetic print")
    targets = {(day, symbol) for day, _, symbol, odd in steps if not odd}
    current = {}
    totals = Counter()
    for frame in frames:
        day = frame.get("day", base.date)
        for row in frame.get("SWQuote", ()):
            if (
                row["exchange"] in ("TWSEOdd", "OTCOdd")
                and row["data_type"] == 2
                and not row["simtrade"]
            ):
                change = steps.pop((day, frame["at"], row["symbol"], True), None)
                if change:
                    row["close"] = str(change.price)
        for tick in ticks(frame):
            symbol = tick["symbol"]
            key = day, symbol
            if key not in targets:
                continue
            change = steps.pop((day, frame["at"], symbol, False), None)
            if change:
                current[key] = change.price
                if change.volume is not None:
                    tick["volume"] = change.volume
            if key in current:
                tick["close"] = str(current[key])
            totals[key] += tick["volume"]
        for row in frame.get("SWQuote", ()):
            if (
                (day, row["symbol"]) in totals
                and row["exchange"] in ("TWSE", "OTC")
                and not row["simtrade"]
                and row["data_type"] == 3
            ):
                row["total_volume"] = totals[day, row["symbol"]]
    if steps:
        raise ValueError("missing trade in synthetic source")
    if case.previous_volume:
        volumes = dict(case.previous_volume)
        universe = tuple(
            {**r, "volume": volumes.get(r["symbol"], r["volume"])} for r in base.universe
        )
        return replace(
            base,
            frames=frames,
            universe=universe,
            source_hash=digest(["verify/v3", base.source_hash, universe, frames]),
        )
    return replace(base, frames=frames, source_hash=digest(["verify/v2", base.source_hash, frames]))


def grid_for(day, reference=100):
    # Bounded synthetic neighborhood of a DEMO instrument, not a live exchange limit.
    center = Decimal(str(reference))
    price = center * Decimal("0.90")
    upper = center * Decimal("1.10")
    result = []
    session = date.fromisoformat(day)
    while price <= upper:
        result.append(price)
        price += stock_tick(price, "TWSE", session)
    return result
