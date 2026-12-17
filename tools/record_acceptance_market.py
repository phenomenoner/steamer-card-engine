"""SuperPy read-only market observation, isolated from accounts and execution."""

from datetime import datetime, time as wall_time, timedelta, timezone
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

ROOT = Path(__file__).resolve().parents[1]
RECORDER = ROOT.parent / "DEMOS/swquote-recorder/recorder.py"
RECORDER_SHA = "9b587e96f2f847db8d616869c9a7cfa98a52b55c91c1ef67832e4568e8b20ca3"
SYMBOLS = ("6116", "2330")
TW = timezone(timedelta(hours=8))
STOP_AT = wall_time(13, 30, 45)
LENGTHS = {"15 分鐘": 15, "30 分鐘": 30, "到收盤": 0}
PYTHON = ROOT / ".venv/Scripts/python.exe"
INGRESS_FIELDS = (
    "symbol",
    "exchange",
    "kind",
    "envelope",
    "match",
    "trial",
    "simtrade",
    "price",
    "qty",
    "test_price",
    "test_qty",
    "msg_seq",
    "entered_ns",
    "decoded_ns",
    "pending",
    "capacity",
    "unsure",
)


def recorder():
    # The existing dual-feed recorder owns field selection, private pipes and
    # bounded writers. Do not import or run its supervisor, controls or retries.
    if sha256(RECORDER.read_bytes()).hexdigest() != RECORDER_SHA:
        raise RuntimeError("請先核對 SuperPy 行情錄製器版本。")
    spec = importlib.util.spec_from_file_location("steamer_recorder", RECORDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def now():
    return datetime.now(TW)


def eligible(day):
    at = now()
    return at.date().isoformat() == day and at.weekday() < 5 and wall_time(8) <= at.time() < STOP_AT


def stamp(value):
    if isinstance(value, bytes):
        try:
            value = value.decode("ascii")
        except UnicodeError:
            return "invalid"
    return value if isinstance(value, str) and re.fullmatch("[0-9:.]{0,32}", value) else "invalid"


class Ingress:
    """Record observable timestamps, not account, auth, packet or callback contents."""

    def __init__(self, sw, sink):
        from steamer_card_engine.live_starwave import _CallbackArrival

        self.client = sw._api.SWQuote._SWQuote__sw_client
        self.clock = SimpleNamespace(mono=time.monotonic_ns)
        self.failed = threading.Event()
        self.sink = sink
        self.errors = 0
        self.original = self.client.on_market_data
        self.boundary = _CallbackArrival(self.client, self)
        self.hook = sys.unraisablehook
        sys.unraisablehook = self.unraisable
        self.client.on_market_data = self.receive

    def unraisable(self, _):
        self.errors += 1
        self.failed.set()

    def receive(self, kind, exchange, symbol, envelope, data):
        decoded = time.monotonic_ns()
        entered = self.boundary.consume()
        try:
            if exchange == "TWSE" and symbol in SYMBOLS and int(kind) in (2, 13):
                try:
                    buf = self.client._queue._dq
                    self.sink.quote(
                        SimpleNamespace(
                            symbol=symbol,
                            exchange=exchange,
                            kind=int(kind),
                            envelope=stamp(envelope),
                            match=stamp(data.MatchTime),
                            trial=stamp(data.TestMatchTime),
                            simtrade=data.IsTestMatch,
                            price=data.MatchPrice,
                            qty=data.MatchQty,
                            test_price=data.TestMatchPrice,
                            test_qty=data.TestMatchQty,
                            msg_seq=data.Sequence,
                            entered_ns=entered,
                            decoded_ns=decoded,
                            pending=len(buf),
                            capacity=buf.maxlen,
                            unsure=self.failed.is_set(),
                        )
                    )
                except Exception:
                    self.errors += 1
                    self.failed.set()
            return self.original(kind, exchange, symbol, envelope, data)
        finally:
            if entered is not None:
                self.boundary.active.release()

    def close(self):
        sys.unraisablehook = self.hook
        self.client.on_market_data = self.original
        self.boundary.close()


def record(
    api,
    rec,
    folder,
    stop,
    day,
    send,
    *,
    instrument=Ingress,
    minutes=15,
    include_value=False,
    clock=time.monotonic,
):
    raw = rec.Capture(folder, 1, "live", SYMBOLS)
    tick = rec.Capture(folder, 1, "live", SYMBOLS, "QuoteTick")
    native = rec.Capture(folder, 1, "live", SYMBOLS, "Ingress")
    native.prefix, native.fields = "ingress", INGRESS_FIELDS
    captures = (raw, tick, native)
    sw = value = monitor = None
    disconnected = threading.Event()
    event_queue = queue.Queue(maxsize=256)
    lost_events = threading.Event()

    def event(label, code, status):
        try:
            event_queue.put_nowait((label, code, status, time.monotonic_ns()))
        except queue.Full:
            lost_events.set()

    def raw_event(item):
        code, status = rec.token(item.event_code), rec.token(item.status_code)
        event("raw", code, status)
        if rec.disconnect_kind(code, status):
            disconnected.set()

    def tick_event(item):
        code = rec.value_event_token(
            item.event_code,
            rec.VALUE_TRANSPORT
            + rec.VALUE_REJECTIONS
            + (
                "SUBSCRIBE_OK",
                "BACKPRESSURE",
                "CALLBACK_SLOW",
                "DROPPED_MESSAGE",
                "CONNECTED",
                "CALLBACK_EXCEPTION",
            ),
        )
        status = rec.value_event_token(
            item.respond_code, rec.VALUE_LIMITS + ("SUCCESSFUL_OPERATION",)
        )
        event("value", code, status)

    def flush():
        while True:
            try:
                label, code, status, ns = event_queue.get_nowait()
            except queue.Empty:
                break
            send("event", channel=label, code=code, status=status, seq_ns=ns)

    def metrics():
        return dict(
            raw=raw.status(),
            tick=tick.status(),
            native=native.status(),
            ingress_errors=monitor.errors if monitor else None,
            uncertain=monitor is None or monitor.failed.is_set(),
            lost_events=lost_events.is_set(),
            disconnected=disconnected.is_set(),
            disk_error=any(c.fail.is_set() for c in captures),
        )

    reason = "stopped"
    try:
        api.set_disconnect_cb(lambda *_: disconnected.set())
        sw = api.SWQuote[0]
        try:
            monitor = instrument(sw, native)
        except Exception:
            send("no_ingress")
        sw.set_event(raw_event)
        sw.set_cb(raw.quote)
        for symbol in SYMBOLS:
            if stop.is_set() or disconnected.is_set() or not eligible(day):
                return "interrupted"
            sw.subscribe(symbol, odd=False)
        if include_value:
            try:
                value = api.Quote
                value.set_cb_event(tick_event)
                value.set_cb_tick(tick.quote)
                for symbol in SYMBOLS:
                    if stop.is_set() or disconnected.is_set() or not eligible(day):
                        return "interrupted"
                    value.subscribe_tick(symbol, odd_lot=False)
            except Exception:
                send("value_unavailable")
        desired = set(SYMBOLS)
        for _ in range(12):
            if stop.is_set() or disconnected.is_set():
                return "interrupted"
            got = {s for s in SYMBOLS if f"TWSE.{s}" in sw.get_subscriptions()}
            try:
                got_value = rec.value_local(value) & desired if value else set()
            except Exception:
                got_value = set()
            if got == desired and (got_value == desired or value is None):
                break
            stop.wait(0.5)
        send("subscribed", symbols=sorted(got), ticks=sorted(got_value))
        if "6116" not in got:
            return "raw_unavailable"
        # One session only, no retry and no unattended re-login.
        started = clock()
        deadline = started + max(
            0, (datetime.combine(now().date(), STOP_AT, tzinfo=TW) - now()).total_seconds()
        )
        for _ in range(20000):
            flush()
            instant = clock()
            remaining = (
                min(deadline, started + minutes * 60) - instant if minutes else deadline - instant
            )
            send("stats", seconds_left=max(0, int(remaining)), **metrics())
            if disconnected.is_set():
                return "disconnected"
            if any(c.fail.is_set() for c in captures):
                return "storage"
            if not eligible(day) or instant >= deadline:
                return "market_end"
            if minutes and remaining <= 0:
                return "duration"
            if stop.wait(1) or (folder / "stop").exists():
                break
        return reason
    finally:
        interrupted = disconnected.is_set()
        for channel, name in ((value, "value"), (sw, "raw")):
            if channel is not None:
                try:
                    channel.unsubscribe_all()
                except Exception:
                    send("unsubscribe_failed", channel=name)
        for c in captures:
            c.close()
        for c in captures:
            c.thread.join(4)
        flush()
        if monitor:
            monitor.close()
        send(
            "capture_end",
            **metrics(),
            interrupted_before_stop=interrupted,
            writer_alive=any(c.thread.is_alive() for c in captures),
        )


def screen_output(send):
    """Forward only the same fixed SDK messages the acceptance center permits."""
    from steamer_card_engine.acceptance_center import console_line

    def display(text, _source):
        safe = console_line(text)
        if safe:
            send("screen", text=safe)

    return display


def watch_parent(rec, stream, stop, finished):
    # On Windows, Popen may refer to the venv launcher. The actual read-only
    # SDK process must observe a lost parent even if blocked in a vendor call.
    rec.read_stop(stream, stop)
    if stop.is_set() and not finished.wait(24):
        os._exit(4)


def worker():
    sys.path.insert(0, str(ROOT / "src"))
    rec = recorder()
    send, fd = rec.wire()
    stop = threading.Event()
    packet = json.loads(sys.stdin.buffer.readline())
    day = packet["day"]
    minutes = packet.get("minutes", 15)
    include_value = packet.get("include_value", False)
    person, password = packet.pop("person"), packet.pop("password")
    finished = threading.Event()
    flags = rec.LoginFlags(report=screen_output(send))
    threading.Thread(target=rec.pump_native, args=(fd, flags), daemon=True).start()
    threading.Thread(
        target=watch_parent, args=(rec, sys.stdin, stop, finished), daemon=True
    ).start()
    sys.stdout = sys.stderr = flags
    api = None
    reason = "failed"
    lock = None
    try:
        if (
            not eligible(day)
            or stop.is_set()
            or not person
            or not password
            or type(minutes) is not int
            or minutes not in LENGTHS.values()
            or type(include_value) is not bool
        ):
            reason = "expired"
            return
        lock = rec.live_lock()
        if lock is None:
            reason = "busy"
            return
        send("loading")
        import importlib.metadata

        if importlib.metadata.version("kgisuperpy") != "2.1.4":
            reason = "sdk"
            return
        import kgisuperpy as sdk

        if stop.is_set() or not eligible(day):
            reason = "expired"
            return
        send("login")
        api = sdk.login(person_id=person, person_pwd=password, simulation=False)
        del person, password
        if (
            not callable(getattr(api, "logout", None))
            or getattr(api, "simulation", None) is not False
        ):
            reason = rec.login_failure(flags.flags)
            return
        send("online", sdk="2.1.4", ca="ca" in flags.flags, api="api" in flags.flags)
        if not stop.is_set() and eligible(day):
            reason = record(
                api, rec, Path.cwd(), stop, day, send, minutes=minutes, include_value=include_value
            )
        else:
            reason = "stopped"
    except BaseException as e:
        send("error", category=type(e).__name__)
    finally:
        logout = False
        if api is not None:
            try:
                logout = api.logout() is not False
            except BaseException:
                pass
        if lock:
            lock.close()
        send("ended", reason=reason, logout=logout)
        finished.set()
        os._exit(0)


def launch():
    import tkinter as tk
    from tkinter import ttk

    window = tk.Tk()
    window.title("Steamer · 盤中唯讀錄製")
    window.configure(bg="#f2f5fa")
    window.resizable(False, False)
    window.attributes("-topmost", True)
    window.after(5000, lambda: window.attributes("-topmost", False))
    outer = tk.Frame(window, bg="#f2f5fa", padx=24, pady=20)
    outer.pack()

    def label(text, size=11, strong=False, color="#183356", parent=outer):
        obj = tk.Label(
            parent,
            text=text,
            font=("Microsoft JhengHei UI", size, "bold" if strong else "normal"),
            bg=parent.cget("bg"),
            fg=color,
            justify="left",
            anchor="w",
        )
        obj.pack(fill="x", pady=3)
        return obj

    label("正式站   /   唯讀行情", 10, True, "#116853")
    label("6116 彩晶   ·   2330 台積電", 19, True)
    label(
        "記錄整張成交、五檔和回呼時間。資料只留在本機。\n不查帳務，不送單。關閉視窗會停止錄製並登出。"
    )
    day = now().date().isoformat()
    label(f"{day}   最晚 13:30:45 登出   ·   斷線不自動重登", 10, False, "#506885")
    form = tk.Frame(outer, bg="white", padx=14, pady=12)
    form.pack(fill="x", pady=(12, 4))

    def field(name):
        label(name, 10, True, parent=form)
        entry = ttk.Entry(form, show="*", font=("Segoe UI", 12), width=43)
        entry.pack(fill="x", pady=(0, 7))
        return entry

    person = field("登入身分證號")
    password = field("密碼")
    label("訂閱後錄製多久", 10, True, parent=form)
    length = ttk.Combobox(
        form, values=tuple(LENGTHS), state="readonly", font=("Microsoft JhengHei UI", 11)
    )
    length.current(0)
    length.pack(fill="x", pady=(0, 6))
    extra = tk.BooleanVar(value=False)
    tk.Checkbutton(
        form,
        text="同時收加值逐筆（另用行情連線，須有權限）",
        variable=extra,
        font=("Microsoft JhengHei UI", 10),
        bg="white",
        fg="#365479",
        anchor="w",
    ).pack(fill="x")
    person.focus()
    info = label("請在此視窗登入，帳密不寫入錄製檔。", 11, True, "#115b93")
    counters = label("等待啟用", 10, False, "#506885")
    console = tk.Text(
        outer,
        width=55,
        height=7,
        wrap="char",
        font=("Microsoft JhengHei UI", 10),
        state="disabled",
        bg="#10263c",
        fg="#e1eff7",
        relief="flat",
        borderwidth=0,
        padx=12,
        pady=9,
    )
    buttons = tk.Frame(outer, bg="#f2f5fa")
    buttons.pack(fill="x", pady=(12, 0))
    worker_process = None
    events = queue.Queue()
    stopping = None
    log = None
    folder = None
    ended = None
    current_day = day
    recording = False
    lost = False
    reader_done = False
    exited_at = None
    value_problem = False
    write_failed = False

    def stream(pipe):
        try:
            for line in pipe:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict) and "kind" in row:
                        events.put(row)
                except (ValueError, UnicodeError):
                    continue
        finally:
            events.put(None)

    def stop():
        nonlocal stopping
        if worker_process is None or (log is not None and log.closed):
            window.destroy()
            return
        if stopping is None:
            stopping = time.monotonic()
            info.configure(text="停止中，正在寫入資料、退訂及登出。")
            abort.configure(state="disabled")
            try:
                worker_process.stdin.close()
            except OSError:
                pass

    def begin():
        nonlocal worker_process, log, folder
        if worker_process is not None:
            return
        if not eligible(day):
            info.configure(text="目前已超過本日錄製時段。請於交易日重新開啟。")
            return
        if not person.get().strip() or not password.get():
            info.configure(text="請在本機輸入登入身分證號和密碼。")
            return
        try:
            rec = recorder()
            minutes = LENGTHS[length.get()]
            include_value = extra.get()
            folder = (
                ROOT
                / "runs"
                / ("live-acceptance-" + day.replace("-", ""))
                / "intraday"
                / ("superpy-" + now().strftime("%H%M%S") + "-" + uuid.uuid4().hex[:8])
            )
            folder.mkdir(parents=True, exist_ok=False)
            log = (folder / "events.jsonl").open("x", encoding="utf8", buffering=1)
            log.write(
                rec.encode(
                    dict(
                        kind="start",
                        **rec.stamp(),
                        symbols=SYMBOLS,
                        day=day,
                        mode="production-readonly",
                        trade_enabled=False,
                        minutes=minutes,
                        include_value=include_value,
                        recorder=RECORDER_SHA,
                        tool=sha256(Path(__file__).read_bytes()).hexdigest(),
                        observer=sha256(
                            (ROOT / "src/steamer_card_engine/live_starwave.py").read_bytes()
                        ).hexdigest(),
                    )
                )
                + "\n"
            )
            worker_process = subprocess.Popen(
                [str(PYTHON), "-I", "-B", str(Path(__file__).resolve()), "--worker"],
                cwd=folder,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            threading.Thread(target=stream, args=(worker_process.stdout,), daemon=True).start()
            worker_process.stdin.write(
                (
                    json.dumps(
                        dict(
                            day=day,
                            person=person.get().strip(),
                            password=password.get(),
                            minutes=minutes,
                            include_value=include_value,
                        )
                    )
                    + "\n"
                ).encode("ascii")
            )
            worker_process.stdin.flush()
            start.configure(state="disabled")
            abort.configure(text="停止並儲存")
            form.pack_forget()
            console.pack(fill="x", before=buttons, pady=(7, 2))
            info.configure(text="正在啟動本機唯讀程序…")
        except Exception:
            info.configure(text="無法啟動。請確認行情錄製器、Python 或本機磁碟。")
            if worker_process is not None:
                stop()
            elif log:
                log.close()
        finally:
            person.delete(0, "end")
            password.delete(0, "end")

    def refresh():
        nonlocal ended, recording, lost, reader_done, exited_at, value_problem, write_failed
        if worker_process is None:
            if not eligible(current_day):
                info.configure(text="目前已超過本日錄製時段。請於交易日重新開啟。")
                start.configure(state="disabled")
            window.after(250, refresh)
            return
        while not events.empty():
            row = events.get_nowait()
            if row is None:
                reader_done = True
                continue
            kind = row["kind"]
            if kind == "screen":
                # Never append any console text to events.jsonl.
                console.configure(state="normal")
                console.insert("end", row["at"][11:23] + "  " + row["text"] + "\n")
                if int(console.index("end-1c").split(".")[0]) > 161:
                    console.delete("1.0", "2.0")
                console.see("end")
                console.configure(state="disabled")
                continue
            if kind not in {
                "loading",
                "login",
                "online",
                "error",
                "no_ingress",
                "event",
                "value_unavailable",
                "subscribed",
                "stats",
                "unsubscribe_failed",
                "capture_end",
                "ended",
            }:
                continue
            try:
                log.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            except OSError:
                lost = True
                write_failed = True
                stop()
            if kind == "ended":
                ended = row
            if kind == "value_unavailable" or (
                kind == "event"
                and row.get("channel") == "value"
                and row.get("code") in ("SUBSCRIBE_FAIL", "DISCONNECTED", "DROPPED_MESSAGE")
            ):
                value_problem = True
            if stopping is not None:
                continue
            if kind in ("loading", "login", "online", "subscribed"):
                info.configure(
                    text=dict(
                        loading="載入 SuperPy 2.1.4…",
                        login="正在登入正式站，請稍候…",
                        online="已登入，正在訂閱兩檔整張行情。",
                        subscribed="已送出訂閱，等待實際行情。",
                    )[kind]
                )
            if kind == "stats":
                raw, tick, native = row["raw"], row["tick"], row["native"]
                recording = "6116" in raw["seen"]
                lost = (
                    lost
                    or any(
                        s.get("dropped", 0) or s.get("copy_errors", 0) for s in (raw, tick, native)
                    )
                    or row["uncertain"]
                    or row["lost_events"]
                )
                info.configure(
                    text=("記錄中" if recording else "等待 6116 行情")
                    + "   ·   "
                    + f"預計剩餘 {row['seconds_left'] // 60:02d} 分 {row['seconds_left'] % 60:02d} 秒"
                    + ("   ·   部分資料待核對" if lost else ""),
                    fg="#97510c" if lost else "#116853",
                )
                optional = (
                    "未啟用"
                    if not extra.get()
                    else "連線或權限異常"
                    if value_problem
                    else f"{tick.get('written', 0):,} 筆"
                )
                counters.configure(
                    text=f"原始行情 {raw.get('written', 0):,}   ·   回呼時間 {native.get('written', 0):,}\n"
                    f"已收到 {', '.join(raw['seen']) or '等待中'}   ·   加值逐筆 {optional}"
                )
        if worker_process.poll() is not None:
            # The child can exit before the pipe reader has published its last frame.
            if exited_at is None:
                exited_at = time.monotonic()
            if not events.empty() or (not reader_done and time.monotonic() - exited_at < 3):
                window.after(80, refresh)
                return
            if not ended:
                ended = dict(kind="interrupted", logout=False)
                try:
                    log.write(json.dumps(ended) + "\n")
                except OSError:
                    write_failed = True
            try:
                log.close()
            except OSError:
                write_failed = True
            if stopping is not None and not write_failed:
                window.destroy()
                return
            reason = ended.get("reason")
            message = {
                "market_end": "已收盤，錄製已結束。",
                "duration": "已達設定時間，錄製已結束。",
                "busy": "已有其他行情錄製器在使用連線。",
                "disconnected": "連線中斷。已保存錄製資料，沒有自動重登。",
                "raw_unavailable": "未取得 6116 原始行情訂閱。",
                "storage": "磁碟或寫入異常，已停止。",
                "stopped": "錄製已停止。",
                "auth": "登入驗證未通過，請核對帳密。",
                "rejected": "券商拒絕登入，請檢查本機登入訊息。",
                "transport": "登入時連線中斷，未重試。",
                "no_login_reply": "未收到登入回報，未重試。",
                "protection": "帳戶或服務受到限制，未重試。",
                "sdk": "此錄製器需要 SuperPy 2.1.4。",
                "expired": "本次設定已失效，沒有登入。",
            }.get(reason, "登入或錄製未完成，請核對 SDK 狀態。")
            if write_failed:
                message = "事件檔寫入失敗，請核對本機磁碟。"
            info.configure(
                text=message + (" 已登出。" if ended.get("logout") else " 未確認登出。"),
                fg="#97510c" if write_failed or not ended.get("logout") else "#15476a",
            )
            abort.configure(text="關閉", state="normal")
            if reason in ("market_end", "duration") and ended.get("logout") and not write_failed:
                window.after(8000, window.destroy)
            return
        if stopping is None and (not eligible(current_day) or (folder / "stop").exists()):
            stop()
        if (
            stopping is not None
            and time.monotonic() - stopping > 25
            and worker_process.poll() is None
        ):
            worker_process.terminate()
        window.after(180, refresh)

    abort = ttk.Button(buttons, text="取消", command=stop)
    abort.pack(side="left")
    start = tk.Button(
        buttons,
        text="登入並開始唯讀錄製",
        command=begin,
        padx=18,
        pady=7,
        fg="white",
        bg="#185aaf",
        activebackground="#134885",
        activeforeground="white",
        font=("Microsoft JhengHei UI", 11, "bold"),
        relief="flat",
    )
    start.pack(side="right")
    window.protocol("WM_DELETE_WINDOW", stop)
    window.after(150, refresh)
    window.mainloop()


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    elif len(sys.argv) == 1:
        launch()
