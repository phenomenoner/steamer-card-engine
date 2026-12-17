"""Taiwan cash-stock session and unit rules for deterministic offline replay."""

from datetime import date, datetime, time
from decimal import Decimal
from enum import StrEnum


BOARD_LOT = "TW_REGULAR_BOARD_LOT"
INTRADAY_ODD_LOT = "TW_INTRADAY_ODD_LOT"
VENUES = ("TWSE", "OTC")
ODD_LOT_OPEN_CHANGE = date(2026, 12, 7)
TWSE_HIGH_PRICE_TICK_CHANGE = date(2027, 7, 5)


class SessionPhase(StrEnum):
    CLOSED = "closed"
    OPENING_TRIAL = "opening_trial"
    CONTINUOUS = "continuous"
    ODD_LOT_AUCTION = "odd_lot_auction"
    CLOSING_TRIAL = "closing_trial"
    CLOSING_AUCTION = "closing_auction"


def session_phase(
    stamp: datetime, session: str, trade_dates: frozenset[date],
) -> SessionPhase:
    """Classify by a Taiwan-local clock and an explicit fixture calendar."""
    day, clock = stamp.date(), stamp.time()
    if day not in trade_dates:
        return SessionPhase.CLOSED
    old_odd_lot = session == INTRADAY_ODD_LOT and day < ODD_LOT_OPEN_CHANGE
    order_open = time(9) if old_odd_lot else time(8, 30)
    first_match = time(9, 10) if old_odd_lot else time(9)
    if order_open <= clock < first_match:
        return SessionPhase.OPENING_TRIAL
    if clock == time(13, 30):
        return SessionPhase.CLOSING_AUCTION
    if first_match <= clock < time(13, 30):
        if session == INTRADAY_ODD_LOT:
            return SessionPhase.ODD_LOT_AUCTION
        return SessionPhase.CONTINUOUS if clock < time(13, 25) else SessionPhase.CLOSING_TRIAL
    return SessionPhase.CLOSED


def stock_tick(value: Decimal, venue: str, trade_date: date) -> Decimal:
    """Return the cash common-stock price step for a verified market schedule."""
    for ceiling, step in _STOCK_TICKS:
        if value < ceiling:
            return step
    if venue == "TWSE" and trade_date >= TWSE_HIGH_PRICE_TICK_CHANGE:
        return Decimal("1")
    return Decimal("5")


_STOCK_TICKS = tuple(
    (Decimal(ceiling), Decimal(step))
    for ceiling, step in (("10", ".01"), ("50", ".05"), ("100", ".10"),
                          ("500", ".50"), ("1000", "1"))
)


def move_stock_ticks(price: Decimal, ticks: int, venue: str, trade_date: date) -> Decimal:
    """Walk the cash equity grid. Just below a boundary the preceding tier applies."""
    if not price.is_finite() or price <= 0 or price % stock_tick(price, venue, trade_date):
        raise ValueError("invalid reference trade price")
    for _ in range(abs(ticks)):
        if ticks > 0:
            price += stock_tick(price, venue, trade_date)
        else:
            price -= stock_tick(price - Decimal("0.01"), venue, trade_date)
        if price <= 0:
            raise ValueError("nonpositive target")
    return price


def shares_per_unit(session: str, lot_size: int) -> int:
    """Return shares per quoted trading unit after the session has been validated."""
    return lot_size if session == BOARD_LOT else 1
