"""Single generation, regular-lot market data for the bounded acceptance examples."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from threading import Event, Lock, local
import time

from .acceptance_session import canonical_time
from .live_plan import Blocked, TZ, step, taipei


class Clock:
    now = staticmethod(taipei)
    mono = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)


@dataclass(frozen=True)
class TradeTick:
    sequence: int
    received: float
    at: datetime
    price: Decimal


@dataclass(frozen=True)
class Sample:
    bid: Decimal
    ask: Decimal
    last: TradeTick
    ticks: tuple[TradeTick, ...]


def decide(plan, fill, ticks, now, deadline):
    """First event wins. On the same event, stop precedes timeout then profit."""
    profit, stop, _ = plan.exits(fill)
    for tick in ticks:
        if tick.at > deadline:
            return "timeout" if now >= deadline else None
        if tick.price <= stop:
            return "stop"
        if tick.at == deadline:
            return "timeout" if now >= deadline else None
        if tick.price >= profit:
            return "profit"
    # A pre-deadline trade can still be in flight at local expiry. The
    # ordered trade stream must first reach the deadline. The caller bounds
    # that wait and never treats a stream gap as an exit signal.
    return None


class Feed:
    """No reconnect reuse, trial/odd-lot trigger, old tick, or unbounded backlog."""

    def __init__(self, plan, low, high, clock=Clock):
        self.clock, self.plan, self.low, self.high = clock, plan, low, high
        self.lock = Lock()
        self.failed = Event()
        self.stream_check = None
        self.stream_idle = None
        self.release_stream = None
        self.source = local()
        self.deliveries = 0
        self.ticks = deque(maxlen=4096)
        self.sequence = 0
        self.book = None
        self.previous = {}

    def require_stream(self):
        if self.stream_check is not None:
            try:
                if not self.stream_check():
                    self.failed.set()
            except Exception:
                self.failed.set()
        if self.failed.is_set():
            raise Blocked("行情中斷或資料異常，停止送單。若有委託或持股請立即人工接手。")

    def event(self, event):
        kind = str(getattr(event, "event_code", "")).lower()
        code = str(getattr(event, "status_code", ""))
        if kind in ("connected", "login_ok") and (self.sequence or self.book is not None):
            self.failed.set()
        if kind in {
            "disconnected",
            "login_fail",
            "subscribe_fail",
            "login_exhausted",
            "unsubscribe_ok",
            "login_not_attempted",
        } or code in {f"SW{i:03}" for i in range(1, 12)}:
            self.failed.set()

    def _price(self, value):
        price = Decimal(str(value))
        if not price.is_finite() or not self.low <= price <= self.high:
            raise ValueError
        return step(price, 0, self.plan.day)

    def receive(self, q):
        try:
            if q.symbol != self.plan.symbol or q.exchange != "TWSE" or q.data_type not in (1, 2):
                return
            with self.lock:
                self.deliveries += 1
                if q.simtrade != 0:
                    self.book = None
                    return
                now, mono = self.clock.now(), self.clock.mono()
                if self.stream_check is not None:
                    arrived, stamp = self.source.current
                    if not stamp or q.datetime != stamp or not 0 <= mono - arrived <= 3:
                        self.failed.set()
                        return
                    mono = arrived
                at = datetime.combine(self.plan.day, canonical_time(q.datetime), tzinfo=TZ)
                if not -0.5 <= (now - at).total_seconds() <= 3:
                    self.book = None
                    if q.data_type == 2 and q.volume > 0 and self.sequence:
                        # Once the stream has started, a discarded trade can
                        # hide either trigger. A later book cannot repair it.
                        self.failed.set()
                    return
                if at < self.previous.get(q.data_type, at):
                    self.failed.set()
                    return
                self.previous[q.data_type] = at
                if q.data_type == 1:
                    self.book = None
                    if not (q.bid_volumes[0] > 0 and q.ask_volumes[0] > 0):
                        return
                    bid, ask = self._price(q.bid_prices[0]), self._price(q.ask_prices[0])
                    if bid < ask:
                        self.book = (at, mono, bid, ask)
                elif q.volume > 0:
                    price = self._price(q.close)
                    self.sequence += 1
                    self.ticks.append(TradeTick(self.sequence, mono, at, price))
        except Exception:
            self.failed.set()

    def expiry_bid(self, deadline, earliest, after, floor):
        """Proof for a separately authorised timer. Never supplies a synthetic trade."""
        with self.lock:
            self.require_stream()
            if not self.stream_idle or not self.stream_idle() or not self.book or not self.ticks:
                return None
            if after < self.ticks[0].sequence - 1:
                raise Blocked("成交紀錄有缺口，請立即在券商端接手。")
            if any(t.at <= deadline and t.sequence > after for t in self.ticks):
                # An unexamined earlier print could change the winning exit.
                return None
            at, received, bid, ask = self.book
            now, mono = self.clock.now(), self.clock.mono()
            if (
                now < deadline
                or at < deadline
                or received < earliest
                or not -0.5 <= (now - at).total_seconds() <= 3
                or not 0 <= mono - received <= 3
                or not floor <= bid < ask
                or self.failed.is_set()
            ):
                return None
            return bid

    def sample(self, after=None):
        with self.lock:
            self.require_stream()
            if not self.book or not self.ticks:
                return None
            at, received, bid, ask = self.book
            last = self.ticks[-1]
            now, mono = self.clock.now(), self.clock.mono()
            if any(not -0.5 <= (now - x).total_seconds() <= 3 for x in (at, last.at)) or any(
                not 0 <= mono - x <= 3 for x in (received, last.received)
            ):
                return None
            if after is not None and after < self.ticks[0].sequence - 1:
                raise Blocked("價格事件有缺口，無法確定先後。")
            ticks = () if after is None else tuple(t for t in self.ticks if t.sequence > after)
            return Sample(bid, ask, last, ticks)
