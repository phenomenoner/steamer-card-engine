"""Disposable Tk process. Only its parent worker receives the private form result."""

import json
from pathlib import Path
import re
import sys
import time


def held_confirmation(win, frame, live, deadline):
    """One deliberate native gesture for the fixed-price supervised round only."""
    import tkinter as tk
    from tkinter import font, ttk

    if not live.get("production") or live.get("readback") or len(live["checks"]) != 3:
        win.destroy()
        return None
    win.resizable(True, True)
    win.rowconfigure(0, weight=1)
    win.columnconfigure(0, weight=1)
    frame.grid(sticky="nsew")
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(1, weight=1)
    red = "#a3201a"
    title = f"正式站實單　{live['hold_symbol']}　買進一張，成交後嘗試自動出場"
    ttk.Label(frame, text=title, foreground=red, font=("Microsoft JhengHei UI", 14, "bold")).grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 10)
    )
    panel = tk.Text(
        frame,
        width=76,
        height=23,
        wrap="char",
        padx=12,
        pady=10,
        font=("Microsoft JhengHei UI", 10),
        relief="flat",
        background="#f2f6fb",
        foreground="#102944",
        spacing3=2,
        takefocus=False,
    )
    scroll = ttk.Scrollbar(frame, command=panel.yview)
    panel.configure(yscrollcommand=scroll.set)
    panel.grid(row=1, column=0, sticky="nsew")
    scroll.grid(row=1, column=1, sticky="ns")
    panel.tag_configure("terms", foreground=red, font=("Microsoft JhengHei UI", 10, "bold"))
    panel.insert("end", live["detail"])
    panel.insert("end", "\n\n按住並放開即表示我確認以下三項\n", "terms")
    panel.insert("end", "\n".join(f"{i}　{s}" for i, s in enumerate(live["checks"], 1)))
    panel.configure(state="disabled")
    footer = ttk.Frame(frame)
    footer.grid(row=3, column=0, columnspan=2, sticky="ew")
    footer.columnconfigure(1, weight=1)
    hint = ttk.Label(frame, foreground=red, wraplength=620)
    hint.grid(row=2, column=0, columnspan=2, sticky="w", pady=8)
    cancel = ttk.Button(footer, text="取消，不送單", command=win.destroy)
    cancel.grid(row=0, column=0, sticky="w")
    meter = ttk.Progressbar(footer, maximum=100)
    meter.grid(row=0, column=1, sticky="ew", padx=12)
    label = f"按住 1 秒同意並啟動 {live['hold_symbol']} 正式實單"
    armed = "放開即授權本輪，移開可取消"
    # No default action, keyboard submit, automatic timeout acceptance or
    # command callback. A press that leaves the button is discarded.
    button = tk.Button(
        footer,
        text=label,
        bg=red,
        fg="white",
        padx=14,
        pady=7,
        activebackground=red,
        activeforeground="white",
        font=("Microsoft JhengHei UI", 10, "bold"),
        takefocus=False,
    )
    button.grid(row=0, column=2, sticky="ew")
    face = font.Font(root=win, font=button.cget("font"))
    footer.columnconfigure(2, minsize=max(face.measure(label), face.measure(armed)) + 44)
    answer = []
    started = None

    def reset(event=None):
        nonlocal started
        started = None
        meter.configure(value=0)
        button.configure(text=label)

    def valid():
        return (
            time.monotonic() < deadline
            and not Path("stop").exists()
            and panel.yview()[1] >= 1
            and win.winfo_viewable()
            and win.focus_displayof() is not None
        )

    def press(event):
        nonlocal started
        reset()
        if 0 <= event.x < button.winfo_width() and 0 <= event.y < button.winfo_height() and valid():
            started = time.monotonic()
        return "break"

    def release(event):
        elapsed = time.monotonic() - started if started is not None else 0
        reset()
        if (
            1 <= elapsed < 8
            and 0 <= event.x < button.winfo_width()
            and 0 <= event.y < button.winfo_height()
            and valid()
        ):
            answer.append(dict(scope=live["scope"], challenge=live["challenge"], gesture="hold"))
            win.destroy()
        return "break"

    def tick():
        now = time.monotonic()
        if now >= deadline or Path("stop").exists():
            win.destroy()
            return
        read = panel.yview()[1] >= 1
        if started is not None:
            if not valid() or now - started >= 8:
                reset()
            else:
                meter.configure(value=min(100, 100 * (now - started)))
                if now - started >= 1:
                    button.configure(text=armed)
        state = "normal" if read else "disabled"
        if button.cget("state") != state:
            button.configure(state=state)
        message = (
            "請核對金額與三項聲明。短按或移開不送單。" if read else "請向下捲動並核對全部內容。"
        )
        hint.configure(text=f"{message}　剩餘 {int(deadline - now) + 1} 秒")
        win.after(75, tick)

    button.bind("<ButtonPress-1>", press)
    button.bind("<ButtonRelease-1>", release)
    button.bind("<Leave>", reset)
    win.bind("<FocusOut>", reset)
    win.bind("<Escape>", lambda e: win.destroy())
    win.update_idletasks()
    width = min(win.winfo_reqwidth(), win.winfo_screenwidth() - 50)
    height = min(win.winfo_reqheight() + 30, win.winfo_screenheight() - 100)
    win.geometry(f"{width}x{height}")
    win.minsize(min(width, 620), min(height, 360))
    cancel.focus_set()
    win.after(1, tick)
    win.mainloop()
    return answer[0] if len(answer) == 1 else None


def prompt(options, timeout):

    import tkinter as tk
    from tkinter import ttk

    live = options if isinstance(options, dict) else None
    stage = live["stage"] if live else ""
    if stage == "confirm":
        timeout = min(timeout, 120)
    deadline = time.monotonic() + timeout
    win = tk.Tk()
    win.title("Steamer · " + (live["title"] if live else "SuperPy 唯讀驗收"))
    win.resizable(False, False)
    win.attributes("-topmost", True)
    frame = ttk.Frame(win, padding=24)
    frame.grid()
    result = []
    if stage == "confirm" and live.get("hold_symbol"):
        return held_confirmation(win, frame, live, deadline)
    if stage == "confirm":
        action = "確認本輪實單授權" if live["production"] else "確認本輪測試站授權"
        if live.get("readback"):
            action = "已另行查證，繼續唯讀核銷"
        color = "#b3261e" if live["production"] else "#154f9c"
        ttk.Label(
            frame, text=live["title"], foreground=color, font=("Microsoft JhengHei UI", 15, "bold")
        ).grid(columnspan=2, sticky="w")
        ttk.Label(
            frame,
            text=live["detail"],
            justify="left",
            wraplength=680,
            font=("Microsoft JhengHei UI", 10),
        ).grid(columnspan=2, sticky="w", pady=9)
        checks = []
        for label in live["checks"]:
            checked = tk.BooleanVar(value=False)
            checks.append(checked)
            ttk.Checkbutton(frame, text=label, variable=checked).grid(
                columnspan=2, sticky="w", pady=2
            )
        ttk.Label(frame, text=f"120 秒內輸入 {live['challenge']} 確認一次", foreground=color).grid(
            row=5, column=0, sticky="w", pady=8
        )
        entry = ttk.Entry(frame, width=12)
        entry.grid(row=5, column=1, sticky="e")
        warn = ttk.Label(
            frame,
            text="取消會繼續保留原批次。" if live.get("readback") else "取消不會送出任何委託。",
            foreground=color,
        )
        warn.grid(row=6, columnspan=2, sticky="w", pady=5)

        def submit():
            if not all(x.get() for x in checks) or entry.get() != live["challenge"]:
                warn.configure(text="請核對上方每項內容、勾選同意並輸入本次確認碼。")
                return
            if time.monotonic() < deadline:
                result.append({"challenge": entry.get(), "scope": live["scope"]})
            win.destroy()

    elif options is None or stage == "login":
        action = "登入並取得帳戶清單"
        ttk.Label(
            frame,
            text=live["title"] if live else "手動登入 · 只讀行情和帳務",
            font=("Microsoft JhengHei UI", 15, "bold"),
        ).grid(columnspan=2, sticky="w")
        ttk.Label(
            frame, text=live["detail"] if live else "程式不送單、改價或撤單。帳密只交給本機 SDK。"
        ).grid(columnspan=2, sticky="w", pady=10)
        env = tk.StringVar(value="測試站")
        ttk.Label(frame, text="環境").grid(row=2, column=0, sticky="w")
        if live:
            ttk.Label(frame, text=live["station"] + " · " + live["symbol"]).grid(row=2, column=1)
        else:
            ttk.Combobox(
                frame,
                textvariable=env,
                state="readonly",
                values=("測試站", "正式站（唯讀）"),
                width=28,
            ).grid(row=2, column=1)
        entries = []
        for i, title in enumerate(
            ["登入身分證號", "密碼"] + ([] if live else ["觀察代號（只查行情）"])
        ):
            ttk.Label(frame, text=title).grid(row=i + 3, column=0, sticky="w", pady=6)
            entry = ttk.Entry(frame, width=30, show="*" if i < 2 else "")
            entry.grid(row=i + 3, column=1)
            entries.append(entry)
        entries[0].focus()
        if not live:
            entries[-1].insert(0, "2330")
        warn = ttk.Label(frame, text="登入後，從 SDK 清單選擇證券帳戶。", foreground="#925410")
        warn.grid(columnspan=2, pady=10)

        def submit():
            if live:
                user, pwd = [e.get() for e in entries]
                if not user.strip() or not pwd:
                    warn.configure(text="請確認登入資料。")
                    return
                result.append([user.strip(), pwd])
                win.destroy()
                return
            user, pwd, symbol = [e.get() for e in entries]
            if not user.strip() or not pwd or not re.fullmatch("[0-9A-Z]{4,8}", symbol.strip()):
                warn.configure(text="請確認登入資料和商品代號。")
                return
            result.append([user.strip(), pwd, symbol.strip(), env.get() == "測試站"])
            win.destroy()

    else:
        action = "選擇帳戶並查核" if live else "確認帳戶並開始唯讀驗收"
        ttk.Label(frame, text="選擇證券帳戶", font=("Microsoft JhengHei UI", 15, "bold")).grid(
            columnspan=2, sticky="w"
        )
        ttk.Label(
            frame,
            text=live["detail"]
            if live
            else "僅列出本次登入可用的證券帳戶。行情訂閱成功後觀察約 60 秒。",
        ).grid(columnspan=2, sticky="w", pady=10)
        choice = ttk.Combobox(
            frame, state="readonly", values=live["labels"] if live else options, width=46
        )
        choice.grid(columnspan=2, sticky="ew", pady=6)
        if not live and len(options) == 1:
            choice.current(0)
        choice.focus()
        warn = ttk.Label(frame, text="", foreground="#925410")
        warn.grid(columnspan=2, pady=6)

        def submit():
            if choice.current() < 0:
                warn.configure(text="請先選擇證券帳戶。")
                return
            result.append(choice.current())
            win.destroy()

    def poll():
        if Path("stop").exists() or time.monotonic() >= deadline:
            win.destroy()
        else:
            win.after(350, poll)

    ttk.Button(frame, text="取消", command=win.destroy).grid(row=8, column=0, sticky="w")
    ttk.Button(frame, text=action, command=submit).grid(row=8, column=1, sticky="e")
    win.after(350, poll)
    win.mainloop()
    return result[0] if result else None


if __name__ == "__main__":
    # ASCII JSON over private pipes, never command-line arguments or a shared console.
    data = json.load(sys.stdin)
    json.dump(prompt(**data), sys.stdout, ensure_ascii=True)
