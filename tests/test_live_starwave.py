"""Installed StarWave decoder and bounded queue with a synthetic source, no login."""

from contextlib import closing
import ctypes
from datetime import date
from decimal import Decimal
from importlib import metadata
import sqlite3
import sys
import threading
from types import MethodType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from steamer_card_engine.live_journal import Journal
from steamer_card_engine.live_plan import Blocked, Plan, day_preset
from steamer_card_engine.live_rehearsal import Scenario


@pytest.fixture
def channel(tmp_path, monkeypatch, request):
    try:
        version = metadata.version("kgisuperpy")
    except metadata.PackageNotFoundError:
        pytest.skip("no installed SDK")
    if version != "2.1.4":
        pytest.skip("2.1.4 only")
    monkeypatch.chdir(tmp_path)
    from kgisuperpy.Quote_sw import SWQuote
    from kgisuperpy.marketdata.quote_starwave import StarWaveQuoteAPI
    from kgisuperpy.marketdata.starwave import sw_client as sw

    # Keep the actual compiled API's storage and callback path. Replace its
    # transport, credential provider and contract downloads before construction.
    client = object.__new__(sw.SWMarketDataClient)
    client.get_build_date = lambda: "offline"
    client._lib = MagicMock()
    client._adapter = None
    client._register_callbacks()
    assert client._lib.swQuoteAdapter_RegEvents.call_args.args[-1] is client._cb_market_data
    client._sub_lock = threading.Lock()
    client._subscriptions = set()
    client._records_lock = threading.Lock()
    client._records = {}
    capacity = 10000 if getattr(request, "param", 2) == 10000 else 2
    client._queue = sw._SWDropQueue(capacity)
    if capacity == 10000:
        client._stop_event = threading.Event()
        client.start_reading = threading.Event()

        def worker():
            client.start_reading.wait()
            client._run()

        client._worker = threading.Thread(target=worker, daemon=True)
        client._worker.start()

        def shutdown():
            client._stop_event.set()
            client.start_reading.set()
            client._worker.join(5)
            assert not client._worker.is_alive()

        request.addfinalizer(shutdown)
    else:
        client._worker = threading.current_thread()
    client._shutdown_done = True
    auth = SimpleNamespace(max_topic=10)
    mocked = dict(
        SWAuth=MagicMock(return_value=auth),
        SWMarketDataClient=MagicMock(return_value=client),
        SWOwlLink=MagicMock(),
        _fetch_tw_stock_contracts=MagicMock(return_value={}),
        _get_config_customer=MagicMock(return_value={}),
    )
    monkeypatch.setattr(sw, "write_log", lambda *args, **kw: None)
    with (
        patch.dict(StarWaveQuoteAPI.__init__.__globals__, mocked),
        patch(
            "requests.sessions.Session.request", side_effect=AssertionError("network forbidden")
        ) as network,
    ):
        api = StarWaveQuoteAPI(auth, uid="local", level="local", max_queue_size=capacity)
        quote = SWQuote.__new__(SWQuote)
        quote._api = api
        day = date(2026, 12, 10)
        price = Decimal("11.05")
        plan = Plan.parse(day_preset(day), day).at_ask(price)
        if getattr(request, "param", None) == "conditional":
            from dataclasses import replace

            plan = replace(plan, case="C", trigger=price)
        host = Scenario(plan, "profit")
        host.SWQuote = [quote]
        with closing(sqlite3.connect(":memory:")) as db:
            attempt = host.attempt(Journal(db))
            original_hook = sys.unraisablehook
            try:
                assert attempt.broker.market_channel() is quote
                quote.set_cb(host.feed.receive)
                if capacity == 2:

                    def tick():
                        data = sw.MarketData()
                        data.BidPrice1, data.AskPrice1 = 11.00, 11.05
                        data.BidQty1 = data.AskQty1 = 1
                        stamp = host.now().strftime("%H:%M:%S.%f").encode()
                        client._cb_market_data(
                            None,
                            int(sw.MsgType.OrderBookData),
                            b"TWSE",
                            b"6116",
                            stamp,
                            ctypes.byref(data),
                        )
                        enqueue((sw, client, host, attempt), "11.15" if host.position else "11.05")
                        consume(client)

                    host.tick = tick
                yield sw, client, host, attempt
            finally:
                if host.feed.release_stream:
                    host.feed.release_stream()
                assert sys.unraisablehook is original_hook
        network.assert_not_called()


def enqueue(channel, price):
    sw, client, host, _ = channel
    data = sw.MarketData()
    data.MatchPrice = float(price)
    data.MatchQty = 1
    at = host.now().strftime("%H:%M:%S.%f")
    data.MatchTime = at.encode()
    client._cb_market_data(
        None, int(sw.MsgType.Trade), b"TWSE", b"6116", at.encode(), ctypes.byref(data)
    )


def consume(client):
    while (item := client._queue.get(timeout=0)) is not None:
        client._process(item)


def test_popped_but_unprocessed_print_still_prevents_book_exit(channel):
    _, client, host, _ = channel
    assert host.feed.stream_idle()
    enqueue(channel, "10.95")
    assert not host.feed.stream_idle()
    item = client._queue.get(timeout=0)
    assert item is not None and not host.feed.stream_idle()
    client._process(item)
    assert host.feed.stream_idle() and not host.feed.failed.is_set()


@pytest.mark.parametrize("overflow", [True, False])
def test_earlier_stop_lost_before_callback_cannot_be_replaced_by_profit(channel, overflow):
    _, client, host, attempt = channel
    buy = host.create_order

    def fill(self, **kwargs):
        result = buy(**kwargs)
        if kwargs["action"] == "B":
            enqueue(channel, "10.95")
            if overflow:
                enqueue(channel, "11.05")
            enqueue(channel, "11.15")
            consume(client)
        return result

    host.create_order = MethodType(fill, host)
    if overflow:
        with pytest.raises(Blocked, match="人工接手"):
            attempt.execute()
        assert [c[0] for c in host.calls] == ["B"]
        assert host.position == 1000 and attempt.db.outstanding() and not attempt.winner
    else:
        attempt.execute()
        assert [c[0] for c in host.calls] == ["B", "S"]
        assert attempt.winner == "stop" and not attempt.db.outstanding()
    assert any(t.price == Decimal("11.15") for t in host.feed.ticks)


@pytest.mark.parametrize(
    "fault", ["clear", "copy", "callback", "decode", "queue", "worker", "full"]
)
def test_stream_failure_stays_latched_at_late_buy_guard(channel, fault):
    sw, client, host, attempt = channel

    def disrupt():
        if fault == "clear":
            client._queue.clear()
        elif fault == "copy":
            with patch.object(
                sw.MarketData, "from_buffer_copy", side_effect=ValueError("copy failed")
            ):
                enqueue(channel, "11.05")
        elif fault == "callback":
            client._on_cb_SWMarketData = lambda *_: None
            enqueue(channel, "11.05")
            consume(client)
        elif fault == "decode":
            client._fill = lambda *_: False
            enqueue(channel, "11.05")
            consume(client)
        elif fault == "queue":
            client._queue = sw._SWDropQueue(2)
        elif fault == "worker":
            client._worker = None
        else:
            for _ in range(3):
                enqueue(channel, "11.05")
            consume(client)
        if fault not in {"queue", "worker"}:
            host.tick()

    attempt.validate_new = disrupt
    with pytest.raises(Blocked, match="人工接手"):
        attempt.execute()
    assert host.feed.failed.is_set() and not host.calls and not attempt.db.outstanding()
    assert not attempt.db.totals("production", host.plan.day)["attempts"]


def test_unknown_channel_cannot_be_armed(channel):
    _, _, host, attempt = channel
    host.SWQuote = [SimpleNamespace()]
    with pytest.raises(Blocked, match="無法核對"):
        attempt.broker.market_channel()


@pytest.mark.parametrize(
    "bad",
    ["time", "symbol", "exchange", "kind", "null", "match", "quantity", "price", "inconsistent"],
)
def test_failure_at_native_callback_cannot_lose_stop_and_select_profit(channel, bad):
    sw, client, host, attempt = channel
    buy = host.create_order

    def fill(self, **kwargs):
        result = buy(**kwargs)
        if kwargs["action"] == "B":
            data = sw.MarketData()
            data.MatchPrice = 0 if bad == "price" else 10.95
            data.TestMatchPrice, data.TestMatchQty = 11.15, 1
            data.TestMatchTime = b"10:00:00"
            data.MatchQty = 0 if bad == "quantity" else 1
            data.Symbol = b"1234" if bad == "inconsistent" else b"6116"
            data.MatchTime = b"10:00:\xff00" if bad == "match" else b"10:00:00"
            client._cb_market_data(
                None,
                99999 if bad == "kind" else int(sw.MsgType.Trade),
                b"\xff" if bad == "exchange" else b"TWSE",
                b"\xff" if bad == "symbol" else b"6116",
                b"\xff" if bad == "time" else b"10:00:00",
                None if bad == "null" else ctypes.byref(data),
            )
            assert host.feed.failed.is_set()
            enqueue(channel, "11.15")
            consume(client)
        return result

    host.create_order = MethodType(fill, host)
    with pytest.raises(Blocked, match="接手"):
        attempt.execute()
    assert not attempt.winner and [x[0] for x in host.calls] == ["B"]
    assert host.position == 1000 and attempt.db.outstanding()


@pytest.mark.parametrize("channel", ["conditional"], indirect=True)
@pytest.mark.parametrize("time_source", ["missing", "envelope", "partial", "invalid", "old", "new"])
def test_real_sdk_does_not_inherit_book_timestamp_for_crossing(channel, time_source):
    sw, client, host, attempt = channel
    sleep = host.sleep

    def publish(seconds):
        if host.elapsed:
            return sleep(seconds)
        host.elapsed = 1.1
        data = sw.MarketData()
        data.BidPrice1, data.AskPrice1 = 11.0, 11.05
        data.BidQty1 = data.AskQty1 = 1
        client._cb_market_data(
            None, int(sw.MsgType.OrderBookData), b"TWSE", b"6116", b"10:00:01", ctypes.byref(data)
        )
        consume(client)
        for index, price in enumerate([11.0, 11.05]):
            data.MatchPrice, data.MatchQty = price, 1
            data.MatchTime = {
                "missing": b"",
                "envelope": b"",
                "partial": b"10",
                "invalid": b"10:00:62",
                "old": [b"09:59:59.8", b"09:59:59.9"][index],
                "new": [b"10:00:00.1", b"10:00:00.2"][index],
            }[time_source]
            envelope = b"" if time_source == "missing" else b"10:00:01"
            client._cb_market_data(
                None, int(sw.MsgType.Trade), b"TWSE", b"6116", envelope, ctypes.byref(data)
            )
        consume(client)

    host.sleep = publish
    if time_source == "new":
        attempt.execute()
        assert [x[0] for x in host.calls] == ["B", "S"]
    else:
        with pytest.raises(Blocked, match="接手"):
            attempt.execute()
        assert not host.calls
    assert not attempt.db.outstanding()


@pytest.mark.parametrize("channel", [10000], indirect=True)
@pytest.mark.parametrize("overflow", [False, True])
def test_full_size_sdk_worker_cannot_mask_a_lost_trade(channel, overflow):
    sw, client, host, attempt = channel
    arrived = threading.Event()
    original = client._on_cb_SWMarketData

    def seen(row):
        original(row)
        if row.data_type == 2 and row.close == 11.15:
            arrived.set()

    client._on_cb_SWMarketData = seen
    start = host.feed.sequence
    enqueue(channel, "10.95")
    # Even non-trigger market messages can evict an earlier actionable trade.
    data = sw.MarketData()
    for _ in range(9998 + int(overflow)):
        client._cb_market_data(
            None, int(sw.MsgType.TotalTrade), b"TWSE", b"6116", b"10:00:00", ctypes.byref(data)
        )
    enqueue(channel, "11.15")
    assert host.feed.failed.is_set() is overflow
    client.start_reading.set()
    assert arrived.wait(5)
    if overflow:
        with pytest.raises(Blocked, match="人工接手"):
            attempt.execute()
        assert not host.calls
    else:
        sample = host.feed.sample(start)
        assert [x.price for x in sample.ticks] == [Decimal("10.95"), Decimal("11.15")]


def test_loss_after_sell_intent_preserves_exposure_and_vetoes_sale(channel):
    _, client, host, attempt = channel

    def disrupt():
        if host.position:
            client._queue.clear()

    attempt.validate_new = disrupt
    with pytest.raises(Blocked, match="接手"):
        attempt.execute()
    assert attempt.winner == "profit" and [c[0] for c in host.calls] == ["B"]
    assert host.position == 1000 and attempt.db.outstanding()


@pytest.mark.parametrize("channel", ["conditional"], indirect=True)
def test_queued_crossing_with_future_exchange_times_predates_local_arming(channel):
    sw, client, host, attempt = channel
    # Both prints are on the local machine BEFORE the authorization boundary.
    for at, price in [(b"10:00:00.2", 11.0), (b"10:00:00.3", 11.05)]:
        data = sw.MarketData()
        data.MatchPrice, data.MatchQty, data.MatchTime = price, 1, at
        client._cb_market_data(
            None, int(sw.MsgType.Trade), b"TWSE", b"6116", at, ctypes.byref(data)
        )
    host.elapsed = 0.1
    sleep = host.sleep

    def late(seconds):
        if host.elapsed < 0.2:
            host.elapsed = 0.4
            consume(client)
            return
        sleep(seconds)

    host.sleep = late
    attempt.execute()
    assert not host.calls and attempt.closed and not attempt.db.outstanding()


def test_untimed_book_cannot_borrow_trade_timestamp(channel):
    sw, client, host, attempt = channel
    enqueue(channel, "11.05")
    data = sw.MarketData()
    data.BidPrice1, data.AskPrice1 = 11.0, 11.05
    data.BidQty1 = data.AskQty1 = 1
    client._cb_market_data(
        None, int(sw.MsgType.OrderBookData), b"TWSE", b"6116", b"", ctypes.byref(data)
    )
    consume(client)
    with pytest.raises(Blocked, match="接手"):
        attempt.execute()
    assert not host.calls and host.feed.failed.is_set()


def test_loss_does_not_prevent_one_owned_cancellation(channel):
    _, client, host, attempt = channel
    host.branch = "cancel"
    buy = host.create_order

    def disrupt(self, **kwargs):
        order = buy(**kwargs)
        client._queue.clear()
        return order

    host.create_order = MethodType(disrupt, host)
    attempt.execute()
    assert [c[0] for c in host.calls] == ["B", "D"]
    assert attempt.closed and not attempt.db.outstanding()


@pytest.mark.parametrize("delay", [0, 0.003])
def test_receipt_is_bound_before_native_argument_decoding(channel, delay):
    sw, client, host, _ = channel
    data = sw.MarketData()
    data.MatchTime, data.MatchPrice, data.MatchQty = b"10:00:00.1", 10.95, 1
    scope = client._register_callbacks.__func__.__globals__
    original = scope["MsgType"]

    def decode(code):
        host.elapsed += delay
        return original(code)

    with patch.dict(scope, {"MsgType": decode}):
        client._cb_market_data(
            None, int(sw.MsgType.Trade), b"TWSE", b"6116", b"10:00:00.1", ctypes.byref(data)
        )
    consume(client)
    assert not host.feed.failed.is_set()
    print_at = host.feed.sample().last
    assert print_at.price == Decimal("10.95")
    assert print_at.received == 0 and host.elapsed == delay


@pytest.mark.parametrize("channel", ["conditional", 2], indirect=True)
def test_callback_straddling_arm_or_buy_cannot_submit(channel):
    sw, client, host, attempt = channel
    started, resume = threading.Event(), threading.Event()
    scope = client._register_callbacks.__func__.__globals__
    original = scope["MsgType"]

    def delayed(code):
        started.set()
        assert resume.wait(5)
        return original(code)

    data = sw.MarketData()
    data.MatchPrice, data.MatchTime, data.MatchQty = 10.95, b"10:00:00.1", 1

    def publish():
        with patch.dict(scope, {"MsgType": delayed}):
            client._cb_market_data(
                None, int(sw.MsgType.Trade), b"TWSE", b"6116", b"10:00:00.1", ctypes.byref(data)
            )

    worker = threading.Thread(target=publish, daemon=True)

    def pause():
        worker.start()
        assert started.wait(5)
        host.elapsed += 0.003

    try:
        if host.plan.trigger:
            pause()
        else:
            attempt.validate_new = pause
        with pytest.raises(Blocked, match="接手"):
            attempt.execute()
    finally:
        resume.set()
        worker.join(5)
    assert not worker.is_alive()
    assert host.feed.failed.is_set() and not host.calls
    assert (
        not attempt.db.outstanding()
        and not attempt.db.totals("production", host.plan.day)["attempts"]
    )


def test_missing_native_entry_marker_fails_closed(channel):
    sw, client, host, attempt = channel
    value = sw.MarketData()
    value.MatchTime, value.MatchPrice, value.MatchQty = b"10:00:00.1", 11.05, 1
    client.on_market_data(sw.MsgType.Trade, "TWSE", "6116", "10:00:00.1", value)
    with pytest.raises(Blocked, match="接手"):
        attempt.execute()
    assert not host.calls


def test_post_fill_overlapping_trade_callbacks_keep_the_position_unresolved(channel):
    sw, client, host, attempt = channel
    started, resume = threading.Event(), threading.Event()
    scope = client._register_callbacks.__func__.__globals__
    original = scope["MsgType"]
    buy = host.create_order

    def delay_first(code):
        if not started.is_set():
            started.set()
            assert resume.wait(5)
        return original(code)

    def competing(self, **kwargs):
        order = buy(**kwargs)
        if kwargs["action"] == "B":
            with patch.dict(scope, {"MsgType": delay_first}):
                worker = threading.Thread(target=enqueue, args=(channel, "10.95"), daemon=True)
                worker.start()
                try:
                    assert started.wait(5)
                    host.elapsed += 0.003
                    enqueue(channel, "11.15")
                    consume(client)
                    assert host.feed.failed.is_set()
                finally:
                    resume.set()
                    worker.join(5)
                assert not worker.is_alive()
                consume(client)
        return order

    host.create_order = MethodType(competing, host)
    with pytest.raises(Blocked, match="接手"):
        attempt.execute()
    assert not attempt.winner and [c[0] for c in host.calls] == ["B"]
    assert host.position == 1000 and attempt.db.outstanding()
