"""Offline checks for the optional supervised SuperPy market-only recorder."""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as Row
import importlib.util
import json
import sys
import threading
import pytest

source = Path(__file__).resolve().parents[1] / "tools/record_acceptance_market.py"
spec = importlib.util.spec_from_file_location("market_probe", source)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


@pytest.fixture
def base(monkeypatch):
    if not probe.RECORDER.is_file():
        pytest.skip("companion SuperPy project required")
    t = datetime(2026, 12, 10, 10, tzinfo=probe.TW)
    monkeypatch.setattr(probe, "now", lambda: t)
    return probe.recorder()


def test_session_scope(base, monkeypatch):
    assert probe.eligible("2026-12-10")
    assert not probe.eligible("2026-12-11")
    monkeypatch.setattr(probe, "now", lambda: datetime(2026, 12, 10, 13, 30, 45, tzinfo=probe.TW))
    assert not probe.eligible("2026-12-10")
    assert probe.stamp(b"09:01:00.000") == "09:01:00.000"
    assert probe.stamp(b"foo") == probe.stamp(b"\xff") == "invalid"


@pytest.mark.parametrize("value_ok", [True, False, None])
def test_market_only_capture_with_no_account_method(base, tmp_path, value_ok):
    class Quotes:
        def __init__(self, kind):
            self.kind = kind
            self.keys = []
            self.ended = 0

        def set_event(self, cb):
            self.event = cb

        set_cb_event = set_event

        def set_cb(self, cb):
            self.cb = cb

        set_cb_tick = set_cb

        def subscribe(self, symbol, *, odd):
            assert not odd
            self.keys.append("TWSE." + symbol)
            self.cb(
                Row(
                    symbol=symbol,
                    exchange="TWSE",
                    data_type=2,
                    datetime="10:01:00",
                    close=11.1,
                    volume=1,
                    simtrade=0,
                    private="not-for-file",
                )
            )

        def subscribe_tick(self, symbol, *, odd_lot):
            assert not odd_lot
            self.keys.append("qtTickv1.TWStock." + symbol)
            self.cb(
                Row(
                    symbol=symbol,
                    exchange="TWSE",
                    odd_lot=False,
                    datetime="20261210100100",
                    close=11.1,
                    volume=1,
                    simtrade=0,
                )
            )

        def get_subscriptions(self):
            return self.keys

        def unsubscribe_all(self):
            self.ended += 1

    raw = Quotes("raw")
    value = Quotes("tick") if value_ok is not False else None
    api = Row(SWQuote=[raw], Quote=value, set_disconnect_cb=lambda cb: None)
    events = []
    stopped = threading.Event()

    def send(kind, **row):
        events.append((kind, row))
        if kind == "stats" and value_ok is not None:
            stopped.set()

    outcome = probe.record(
        api,
        base,
        tmp_path,
        stopped,
        "2026-12-10",
        send,
        instrument=lambda *_: None,
        include_value=value_ok is not None,
        clock=iter([0, 900]).__next__ if value_ok is None else lambda: 0,
    )
    assert outcome == ("duration" if value_ok is None else "stopped") and raw.ended == 1
    assert not value or value.ended == int(value_ok is True)
    assert events[-1][0] == "capture_end" and not events[-1][1]["writer_alive"]
    assert not events[-1][1]["disk_error"] and events[-1][1]["raw"]["written"] == 2
    assert events[-1][1]["tick"].get("written", 0) == (2 if value_ok else 0)
    assert value_ok is not None or not value.keys
    saved = next(tmp_path.glob("quotes-*.jsonl")).read_text("utf8")
    assert "not-for-file" not in saved
    assert [json.loads(x)["raw"]["symbol"] for x in saved.splitlines()] == list(probe.SYMBOLS)


def test_native_measurement_with_installed_callback_without_login(base, tmp_path, monkeypatch):
    import ctypes
    from unittest.mock import MagicMock

    monkeypatch.chdir(tmp_path)
    from kgisuperpy.marketdata.starwave import sw_client as sw

    client = object.__new__(sw.SWMarketDataClient)
    client._lib = MagicMock()
    client._adapter = None
    client._queue = sw._SWDropQueue(2)
    client._register_callbacks()
    stub = Row(_api=Row(SWQuote=Row(_SWQuote__sw_client=client)))
    raw = base.Capture(tmp_path, 1, "offline", probe.SYMBOLS, "Ingress")
    raw.prefix, raw.fields = "ingress", probe.INGRESS_FIELDS
    hook = sys.unraisablehook
    obs = probe.Ingress(stub, raw)
    try:
        data = sw.MarketData()
        data.MatchPrice = 11.05
        data.MatchQty = 1
        data.MatchTime = b"10:00:00.121"
        client._cb_market_data(
            None, int(sw.MsgType.Trade), b"TWSE", b"6116", b"10:00:00.122", ctypes.byref(data)
        )
        assert client._queue.get(timeout=0)[2] == "6116"
        assert not obs.failed.is_set()
    finally:
        obs.close()
        raw.close()
        raw.thread.join(3)
    assert sys.unraisablehook is hook
    payload = json.loads(next(tmp_path.glob("ingress-*.jsonl")).read_bytes())["raw"]
    assert payload["entered_ns"] <= payload["decoded_ns"] and not payload["unsure"]
    assert payload["match"] == "10:00:00.121" and payload["price"] == 11.05


def test_screen_uses_acceptance_masks_only(base):
    rows = []
    flags = base.LoginFlags(
        report=probe.screen_output(lambda kind, **row: rows.append((kind, row["text"])))
    )
    flags.write("test-sensitive-unknown\n")
    flags.write("--- IsSucceed:True ReplyString:private-secret\n")
    flags.write("[系統訊息] API 加載完成，歡迎使用。\n")
    assert ("screen", "[系統訊息] API 加載完成，歡迎使用。") in rows
    assert "private-secret" not in str(rows) and "test-sensitive" not in str(rows)


def test_parent_eof_limits_a_stuck_readonly_worker(monkeypatch):
    exited = []
    timers = []
    stop = threading.Event()
    rec = Row(read_stop=lambda stream, flag: flag.set())
    monkeypatch.setattr(probe.os, "_exit", exited.append)
    probe.watch_parent(rec, object(), stop, Row(wait=lambda timeout: timers.append(timeout)))
    assert exited == [4] and timers == [24] and stop.is_set()
    finished = threading.Event()
    finished.set()
    probe.watch_parent(rec, object(), stop, finished)
    assert exited == [4]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk client")
def test_dialog_drain_and_in_memory_console(base, monkeypatch, tmp_path):
    import io
    import tkinter as tk
    from tkinter import ttk

    backend = tmp_path / "src" / "steamer_card_engine"
    backend.mkdir(parents=True)
    (backend / "live_starwave.py").write_text("offline placeholder")
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    root = tk.Tk()
    root.withdraw()
    monkeypatch.setattr(tk, "Tk", lambda: root)
    # Give the UI a process that has exited before its pipe's last frame.
    released = threading.Event()
    ready = threading.Event()

    def lines():
        ready.set()
        yield json.dumps(
            dict(
                kind="screen",
                at="2026-12-10T10:00:00.500+08:00",
                text="[系統訊息] API 加載完成，歡迎使用。",
            )
        )
        if not released.wait(5):
            return
        yield json.dumps(dict(kind="ended", reason="duration", logout=True))

    proc = Row(stdin=io.BytesIO(), stdout=lines(), poll=lambda: 0)
    fake_requests = []

    def spawn(*args, **kw):
        assert "dummy" not in str(args)
        fake_requests.append(kw["cwd"])
        return proc

    monkeypatch.setattr(probe.subprocess, "Popen", spawn)

    def widgets(widget):
        for child in widget.winfo_children():
            yield child
            yield from widgets(child)

    checks = []

    def act():
        elements = list(widgets(root))
        for field in elements:
            if isinstance(field, ttk.Entry) and not isinstance(field, ttk.Combobox):
                field.insert(0, "dummy")
        next(w for w in elements if isinstance(w, tk.Button)).invoke()
        checks.append(ready.wait(2))
        root.after(350, release)

    def release():
        text = next(w for w in widgets(root) if isinstance(w, tk.Text))
        checks.append("API 加載完成" in text.get("1.0", "end"))
        released.set()
        root.after(550, root.destroy)

    errors = []
    root.report_callback_exception = lambda *a: errors.append(a[0])
    root.after(10, act)
    root.after(5000, root.destroy)
    probe.launch()
    released.set()
    assert not errors and checks == [True, True] and len(fake_requests) == 1
    config = json.loads(proc.stdin.getvalue())
    assert config["minutes"] == 15 and config["include_value"] is False
    saved = (fake_requests[0] / "events.jsonl").read_text("utf8")
    assert "API 加載完成" not in saved and "dummy" not in saved
    events = list(map(json.loads, saved.splitlines()))
    assert [ev["kind"] for ev in events] == ["start", "ended"] and events[-1]["logout"]
