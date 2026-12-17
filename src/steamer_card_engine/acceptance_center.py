"""Per-workspace process ownership, bounded termination and local evidence retrieval."""

from __future__ import annotations
import base64
from collections import OrderedDict, deque
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from uuid import uuid4

from .acceptance_report import now, read, save, support, fingerprints
from .card_program import ProgramError, table


# The SDK also prints credentials-adjacent free text, paths, whole account tables and reports.
# Preserve the known 2.1.4 console lines, never forward arbitrary stdout to an operator or to disk.
_SDK_TEXT = {
    "尚未提供子帳號功能",
    "登錄失敗：帳號或密碼欄位不可為空。",
    "路徑設定完成（環境=正式下單環境）。",
    "路徑設定完成（環境=虛擬下單環境）。",
    "連線超時，請檢查網路狀態。",
    "請重新安裝 CGEnvDetectATL、KGICGCAPIATL2 元件。",
    "登入過程中連線中斷。",
    "等待登入回報失敗，請檢查帳號密碼或憑證狀態。",
    "連線失敗，請檢查網路狀態。",
    "偵測到主動斷線",
    "偵測到斷線，觸發使用者定義的回呼函式...",
    "連線中收到舊連線的斷線通知，繼續等待連線結果。",
    "偵測到尚未登出，先自動登出。",
    "CA 驗證通過，帳務與下單功能已初始化。",
    "API 加載完成，歡迎使用。",
    "MSMP 物件初始化完成。",
    "USMSMP 物件初始化完成。",
    "Token無效，停止初始化行情與資料",
    "Order 及 Account已加載 ,開始進行補檔",
    "補檔完成",
    "開始訂閱服務初始化。",
    "未收到響應",
    "商品代碼不存在，請輸入正確商品代碼。",
}


def console_line(line):
    line = line.strip()
    if line.startswith("[系統訊息] ") and line[7:] in _SDK_TEXT:
        return line
    if line in {
        "尚未登入python api",
        "輸入帳號錯誤",
        "TradeCom被釋放！",
        "----- TradeCom Python API detect : Windows platform -----",
    }:
        return line
    if re.fullmatch(
        r"-+ On(?:Connected|Disconnected|LogonResponse)\(\) -+"
        r"|\[系統訊息\]登入失敗，憑證錯誤代碼：-?[0-9]{1,10}"
        r"|\[系統訊息\] 開始訂閱服務初始化 \(通道 [0-9]{1,3}\)。",
        line,
    ):
        return line
    if line.startswith("[系統訊息] 設定證券帳號 broker_id:"):
        return "[系統訊息] 設定證券帳號 broker_id: [已遮蔽]"
    response = re.fullmatch(r"(--- IsSucceed:(?:True|False|[01]) ReplyString:)(.*)", line)
    if response:
        value = response[2]
        if value not in {
            "",
            "OK",
            "Success",
            "登入成功",
            "登入失敗",
            "密碼錯誤",
            "帳號或密碼錯誤",
            "憑證驗證失敗",
        }:
            value = "[已遮蔽]"
        return response[1] + value
    return None


class AcceptanceCenter:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.lock = threading.RLock()
        self.active = None
        self.process = None
        self.closed = False
        self.consoles = OrderedDict()
        self.preview = None

    def folder(self, key):
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError("無效的驗收編號。")
        folder = self.root / key
        if folder.resolve() != folder or not folder.is_dir():
            raise ValueError("查無這次驗收。")
        return folder

    def snapshot(self, key):
        folder = self.folder(key)
        try:
            row = read(folder, "result.json")
            sealed = (folder / "sha256.json").is_file()
            if sealed and read(folder, "sha256.json") != fingerprints(folder):
                return dict(
                    id=key,
                    status="interrupted",
                    message="驗收檔案檢查碼不符。",
                    checks=[],
                    exportable=False,
                )
            row["exportable"] = sealed
            if not sealed and key != self.active:
                code = ""
                if (folder / "exit.json").is_file():
                    number = read(folder, "exit.json")["code"]
                    code = f" · 退出碼 0x{number & 0xFFFFFFFF:08X}"
                last = row.get("message", "未知")
                row.update(
                    status="interrupted",
                    message=f"程序中斷，報告未封存{code}。最後進度「{last}」。",
                )
            elif not sealed:
                row["status"] = "running"
            return row
        except (OSError, ValueError):
            return dict(
                id=key,
                status="interrupted",
                message="無法讀取本次驗收紀錄。",
                checks=[],
                exportable=False,
            )

    def overview(self, selected=None):
        from .live_admission import summary

        with self.lock:
            keys = sorted(
                (
                    f
                    for f in self.root.glob("*")
                    if re.fullmatch("[0-9a-f]{32}", f.name) and f.is_dir() and f.resolve() == f
                ),
                key=lambda f: f.stat().st_mtime_ns,
                reverse=True,
            )[:20]
            key = selected or self.active or (keys[0].name if keys else None)
            result = self.snapshot(key) if key else None
            if result and key in self.consoles:
                result["console"] = list(self.consoles[key])
            return dict(
                login_prompt="isolated",
                trading=summary(),
                active=self.active,
                history=[
                    {
                        k: v
                        for k, v in self.snapshot(f.name).items()
                        if k in ("id", "started", "status", "mode")
                    }
                    for f in keys
                ],
                result=result,
                readonly=os.environ.get("STEAMER_ACCEPTANCE_LOGIN") == "1",
            )

    def start(self, data):
        mode = table(data, "acceptance", "mode")["mode"]
        if (
            mode not in ("offline", "readonly")
            or mode == "readonly"
            and os.environ.get("STEAMER_ACCEPTANCE_LOGIN") != "1"
        ):
            raise ValueError("請從專用啟動器開啟唯讀驗收。")
        return self._spawn(mode)

    def trade(self, operation, data):
        from .live_admission import current_version, desktop_enabled, preview, restrictions
        from .live_journal import ledger
        from .live_plan import Blocked, taipei

        with self.lock:
            if self.active or self.closed:
                raise ProgramError("ACTIVE_ACCEPTANCE", "mode", "已有驗收或正在關閉。")
            saved, self.preview = self.preview, None
            try:
                if operation == "preview":
                    self.preview, result = preview(data, self.root)
                    return result
                if not desktop_enabled():
                    raise Blocked("請使用 Tauri 專用工作台。")
                now = taipei()
                if operation == "recover" and data == {}:
                    with ledger() as db:
                        pending = db.outstanding()
                        if not pending:
                            raise Blocked("查無需要復原的批次。")
                    return self._spawn("recover", {"prior": pending[0], "version": current_version()})
                if operation != "start" or saved is None:
                    raise Blocked("請先重新演練。")
                plan = saved.consume(data, now)
                with ledger() as db:
                    blocked = restrictions(plan, db, self.root, saved.version, now)
                if blocked:
                    raise Blocked("".join(blocked))
                return self._spawn("trade", {"plan": plan.data(), "stamp": plan.stamp,
                                              "version": saved.version})
            except Blocked as exc:
                raise ValueError(str(exc)) from None

    def _spawn(self, mode, request=None):
        with self.lock:
            if self.active or self.closed:
                raise ProgramError("ACTIVE_ACCEPTANCE", "mode", "同一工坊已有驗收或正在關閉。")
            self.preview = None
            key = uuid4().hex
            folder = self.root / key
            folder.mkdir(parents=True, exist_ok=False)
            if request is not None:
                save(folder, "request.json", request)
            save(
                folder,
                "result.json",
                dict(
                    id=key,
                    mode=mode,
                    started=now(),
                    status="running",
                    checks=[],
                    phase="R0",
                    message="正在啟動隔離驗收程序",
                ),
            )
            env = {
                **os.environ,
                "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                "PYTHONUTF8": "1",
                "PYTHONNOUSERSITE": "1",
            }
            python = Path(sys.executable)
            if python.name.lower() == "pythonw.exe":
                python = python.with_name("python.exe")
            try:
                proc = subprocess.Popen(
                    [
                        str(python),
                        "-u",
                        "-B",
                        "-P",
                        "-m",
                        "steamer_card_engine.acceptance_worker",
                        str(folder),
                        mode,
                    ],
                    cwd=folder,
                    env=env,
                    stdin=subprocess.PIPE if request is not None else subprocess.DEVNULL,
                    stdout=subprocess.PIPE if mode != "offline" else subprocess.DEVNULL,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                raise ValueError("無法啟動驗收程序，請檢查 Python 環境。") from None
            self.active = key
            self.process = proc
            if self.closed and request is not None:
                self._signal_stop(proc, folder)
            reader = None
            if proc.stdout is not None:
                lines = self.consoles[key] = deque(maxlen=160)
                if len(self.consoles) > 20:
                    self.consoles.popitem(last=False)
                reader = threading.Thread(
                    target=self._drain, args=(proc.stdout, lines), daemon=True
                )
                reader.start()
            threading.Thread(target=self._watch, args=(proc, folder, reader), daemon=True).start()
            return self.overview(key)

    @staticmethod
    def _drain(stream, lines):
        # Keep draining even when a native library emits a very long line or invalid UTF-8.
        with stream:
            truncated = False
            for chunk in iter(lambda: stream.readline(4096), b""):
                end = chunk.endswith(b"\n")
                if end and not truncated:
                    message = console_line(chunk.decode("utf-8", errors="replace"))
                    if message:
                        lines.append(dict(at=now(), text=message))
                truncated = not end

    def _watch(self, proc, folder, reader):
        try:
            if getattr(proc, "stdin", None) is not None:
                proc.wait()
                proc.stdin.close()
            else:
                proc.wait(timeout=930)
        except subprocess.TimeoutExpired:
            self._stop_proc(proc, folder)
        finally:
            if reader:
                reader.join(timeout=2)
            if proc.returncode is not None and not (folder / "sha256.json").exists():
                try:
                    save(folder, "exit.json", {"code": proc.returncode})
                except OSError:
                    pass
            with self.lock:
                if self.process is proc:
                    self.process = self.active = None

    @staticmethod
    def _signal_stop(proc, folder):
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        if folder is not None:
            try:
                (folder / "stop").touch()
            except OSError:
                pass

    def disarm(self):
        # Called from the desktop EOF thread. Do not wait for the request lock.
        # _spawn checks closed again after publishing its pipe, so losing the
        # owner during Popen cannot leave a newly created worker armed either.
        self.closed = True
        proc = self.process
        key = self.active
        if getattr(proc, "stdin", None) is not None:
            self._signal_stop(proc, self.root / key if key else None)

    @staticmethod
    def _stop_proc(proc, folder):
        if getattr(proc, "stdin", None) is not None:
            # Never kill an in-flight operation.
            AcceptanceCenter._signal_stop(proc, folder)
            proc.wait()
            return
        try:
            (folder / "stop").touch()
            proc.wait(timeout=12)
        except (OSError, subprocess.TimeoutExpired):
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

    def stop(self, key):
        with self.lock:
            if self.active != key or not self.process:
                raise ValueError("這次驗收已不在執行中。")
            folder = self.folder(key)
            if getattr(self.process, "stdin", None) is not None:
                self._signal_stop(self.process, folder)
            else:
                (folder / "stop").touch()
            if not hasattr(self.process, "stop_requested"):
                self.process.stop_requested = True
                threading.Thread(
                    target=self._stop_proc, args=(self.process, folder), daemon=True
                ).start()
            return self.overview(key)

    def close(self):
        self.disarm()
        with self.lock:
            if self.process:
                self._stop_proc(self.process, self.folder(self.active))

    def export(self, key):
        try:
            return {"content": base64.b64encode(support(self.folder(key))).decode("ascii")}
        except (OSError, ValueError):
            raise ValueError("驗收檔案不完整或檢查碼有異，無法匯出。") from None
