"""Guard the isolated worker's SuperPy 2.1.4 channel before its first subscription.

The public callback runs *after* a drop-oldest queue. Bind only this instance,
leaving the installed SDK, other channels and read-only sessions untouched.
"""

from collections import deque
import re
import sys
from threading import Lock, RLock, local
from types import CodeType

from .acceptance_session import canonical_time
from .live_plan import Blocked


def _validate_time(value):
    # datetime.time.fromisoformat also accepts partial times and a timezone.
    # Require a complete local market time with no trailing rubbish.
    if not re.fullmatch(
        r"(?:[0-9]{6}(?:[0-9]{3}|[0-9]{6})?|[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?|[0-9]{6}\.[0-9]{1,6})",
        value,
    ):
        raise ValueError
    canonical_time(value)


class _CallbackArrival:
    """Timestamp the SDK's actual Python callback before its first decode.

    Only this code object is monitored in the one-session worker. Nothing
    changes in the vendor DLL or in the registered callback pointer.
    """

    def __init__(self, client, feed):
        self.feed = feed
        self.active = Lock()
        self.state = local()
        self.monitor = sys.monitoring
        self.event = self.monitor.events.PY_START
        self.name = "steamer.starwave.arrival"
        self.closed = False
        try:
            (self.code,) = (
                code
                for code in client._register_callbacks.__func__.__code__.co_consts
                if isinstance(code, CodeType) and code.co_name == "_on_market_data"
            )
            # CPython reserves 0, 1, 2 and 5 for standard tools. Never take
            # an occupied id or replace another tool's callback.
            self.tool = next(
                i
                for i in (3, 4)
                if self.monitor.get_tool(i) is None
                and not self.monitor.get_events(i)
                and not self.monitor.get_local_events(i, self.code)
            )
            self.monitor.use_tool_id(self.tool, self.name)
        except Exception as exc:
            raise Blocked("無法辨識行情回呼的收件起點，停止本輪。") from exc
        try:
            prior = self.monitor.register_callback(self.tool, self.event, self.begin)
            if prior is not None:
                self.monitor.register_callback(self.tool, self.event, prior)
                self.monitor.free_tool_id(self.tool)
                self.closed = True
                raise ValueError
            self.monitor.set_local_events(self.tool, self.code, self.event)
        except Exception as exc:
            self.close()
            raise Blocked("無法啟用行情收件時間核對，停止本輪。") from exc

    def begin(self, code, offset):
        # A second native producer overtaking an unfinished callback makes
        # local order ambiguous. Never let its later price decide the exit.
        if not self.active.acquire(blocking=False):
            self.feed.failed.set()
            return
        self.state.when = self.feed.clock.mono()

    def consume(self):
        when = getattr(self.state, "when", None)
        self.state.when = None
        if when is None:
            self.feed.failed.set()
        return when

    def intact(self):
        return (
            not self.active.locked()
            and self.monitor.get_tool(self.tool) == self.name
            and self.monitor.get_local_events(self.tool, self.code) == self.event
        )

    def close(self):
        if not self.closed and self.monitor.get_tool(self.tool) == self.name:
            self.closed = True
            self.monitor.set_local_events(self.tool, self.code, 0)
            self.monitor.register_callback(self.tool, self.event, None)
            self.monitor.free_tool_id(self.tool)


def watch_channel(quote, feed):
    from kgisuperpy.marketdata.starwave.starwave_api import _CB_MarketData
    from kgisuperpy.marketdata.starwave.sw_client import MsgType, SWMarketDataClient, _SWDropQueue

    def source():
        return quote._api.SWQuote._SWQuote__sw_client

    try:
        client = source()
        queue = client._queue
        cond = queue._cond
        worker = client._worker
        native_callback = client._cb_market_data
        receive, process = client.on_market_data, client._process
        if (
            type(client) is not SWMarketDataClient
            or type(native_callback) is not _CB_MarketData
            or type(queue) is not _SWDropQueue
            or type(cond._lock) is not type(RLock())
            or receive.__func__ is not SWMarketDataClient.on_market_data
            or process.__func__ is not SWMarketDataClient._process
            or feed.stream_check is not None
            or client.get_subscriptions()
        ):
            raise ValueError
    except Exception as exc:
        raise Blocked("無法核對 SDK 行情通道，不啟用交易。") from exc

    incoming = None

    class WatchedBuffer(deque):
        # Both methods run under _SWDropQueue's condition. Latch loss before
        # the SDK can discard the oldest item and wake its consumer.
        pending = 0

        def append(self, item):
            if incoming is None or len(self) >= self.maxlen:
                feed.failed.set()
            super().append((item, incoming))
            self.pending += 1

        def clear(self):
            feed.failed.set()
            super().clear()

    def watched(kind, exchange, symbol):
        return (
            kind in (MsgType.Trade, MsgType.OrderBookData)
            and exchange == "TWSE"
            and symbol == feed.plan.symbol
        )

    def on_unraisable(_error):
        # ctypes reports failures while converting the vendor callback's
        # arguments here, before on_market_data. In the dedicated process
        # any such failure is disqualifying. Never log raw callback values.
        feed.failed.set()

    original_hook = sys.unraisablehook

    def release():
        feed.failed.set()
        if sys.unraisablehook is on_unraisable:
            sys.unraisablehook = original_hook
        arrival.close()

    def verify_raw(kind, exchange, symbol, msg_time, data):
        if kind not in (MsgType.Trade, MsgType.OrderBookData):
            return None
        if not watched(kind, exchange, symbol) or data.IsTestMatch not in (0, 1):
            raise ValueError
        if data.Symbol and data.Symbol.decode("ascii") != symbol:
            raise ValueError
        if kind == MsgType.OrderBookData:
            _validate_time(msg_time)
            return msg_time
        if not data.IsTestMatch:
            # A trade needs its own match timestamp. The SDK otherwise
            # substitutes the envelope or retains a prior book/trade time.
            if not data.MatchPrice > 0 or data.MatchQty <= 0:
                raise ValueError
            stamp = data.MatchTime.decode("ascii")
            _validate_time(stamp)
            return stamp
        return None

    def ingress(kind, exchange, symbol, msg_time, data):
        nonlocal incoming
        arrived = arrival.consume()
        if arrived is None:
            return
        # 2.1.4 can log a native copy failure and return without enqueuing.
        # Its Condition is reentrant. A consumer cannot pop between the two
        # lengths, even when multiple native producer threads run.
        with cond:
            before = len(buffer)
            try:
                stamp = verify_raw(kind, exchange, symbol, msg_time, data)
                incoming = (arrived, stamp)
                receive(kind, exchange, symbol, msg_time, data)
            except Exception:
                feed.failed.set()
            finally:
                incoming = None
                arrival.active.release()
                if watched(kind, exchange, symbol) and len(buffer) != before + 1:
                    feed.failed.set()

    def deliver(envelope):
        # One SDK data worker delivers synchronously. Missing callbacks
        # (including swallowed processing errors) invalidate the whole run.
        before = feed.deliveries
        item = ()
        try:
            item, provenance = envelope
            feed.source.current = provenance
            process(item)
        except Exception:
            feed.failed.set()
            raise
        finally:
            feed.source.current = None
            if not item or (watched(*item[:3]) and feed.deliveries != before + 1):
                feed.failed.set()
            # A record removed from the SDK queue may still be decoding or
            # waiting for Feed.lock. Do not mistake that interval for silence.
            with cond:
                buffer.pending -= 1
                if buffer.pending < 0:
                    feed.failed.set()

    def idle():
        with cond:
            return not buffer.pending and not buffer and arrival.intact()

    def intact():
        with cond:
            return (
                source() is client
                and arrival.intact()
                and sys.unraisablehook is on_unraisable
                and client._cb_market_data is native_callback
                and client._queue is queue
                and queue._dq is buffer
                and queue._cond is cond
                and client.on_market_data is ingress
                and client._process is deliver
                and client._worker is worker
                and worker.is_alive()
            )

    with cond:
        original = queue._dq
        if type(original) is not deque or original or not original.maxlen:
            raise Blocked("SDK 行情佇列已有資料或格式不符，不啟用交易。")
        buffer = WatchedBuffer(maxlen=original.maxlen)
        arrival = _CallbackArrival(client, feed)
        queue._dq = buffer
        feed.release_stream = release
        sys.unraisablehook = on_unraisable
        client.on_market_data = ingress
        client._process = deliver
        feed.stream_idle = idle
        feed.stream_check = intact
    feed.require_stream()
