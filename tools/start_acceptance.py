"""Local operator launcher for the source checkout; the portable build stays offline."""

from http.client import HTTPConnection
import json
import os
import subprocess
import socket
import threading
import webbrowser
import sys
from pathlib import Path
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "frontend/src-tauri/target/release/steamer-desktop.exe"


def open_window(url, data):
    # A shared Edge process may hand the URL to another browser and exit immediately.
    # Keep this profile private to this workbench, including on repeat launches.
    for root in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if not os.environ.get(root):
            continue
        edge = Path(os.environ[root]) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            return subprocess.Popen([
                str(edge), "--user-data-dir=" + str(data / "app-edge"),
                "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
                "--app=" + url, "--window-size=1380,920",
            ])
    raise SystemExit("找不到 Microsoft Edge。請用 Start-Acceptance.cmd 開啟瀏覽器版。")


def close_window(process):
    """When shutdown originates in the service, close only windows of our own Edge."""
    if process.poll() is not None:
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    @callback
    def close(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process.pid and process.poll() is None and user32.IsWindowVisible(hwnd):
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True

    user32.EnumWindows(close, 0)


class WorkbenchServer(uvicorn.Server):
    """Only the server that launched the dedicated window owns its lifetime."""

    window = None

    def watch_window(self, process):
        process.wait()
        self.should_exit = True

    def own_desktop_pipe(self, fd):
        """A dedicated pipe has one writer, the owning Tauri process."""
        try:
            os.read(fd, 1)  # EOF also covers a crash or forced exit of the native host.
        finally:
            # Uvicorn may keep draining existing HTTP requests for some time.
            # Revoke first, without waiting for shutdown or for a worker to finish.
            try:
                state = getattr(self.config.app, "state", None)
                service = getattr(state, "workshop_v3", None)
                if service is not None:
                    service.acceptance.disarm()
            finally:
                self.should_exit = True

    def desktop_ready(self, port):
        threading.Thread(
            target=self.own_desktop_pipe, args=(sys.stdin.fileno(),), daemon=True
        ).start()
        print(f"STEAMER_READY {port}", flush=True)

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started and not self.should_exit:
            self.on_ready()

    def on_ready(self):
        pass

    def open_app(self, url, data):
        self.window = open_window(url, data)
        threading.Thread(target=self.watch_window, args=(self.window,), daemon=True).start()


def existing_center(port):
    # Check the existing local service before reusing a busy port. No broker login.
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    base = "/api/offline/workshop/v3"
    headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
    try:
        conn.request("POST", base + "/session", "{}", headers)
        token = json.loads(conn.getresponse().read(8192))["token"]
        headers["Authorization"] = "Bearer " + token
        conn.request("GET", base + "/acceptance", headers=headers)
        state = json.loads(conn.getresponse().read(1024 * 1024))
        return state.get("readonly") and state.get("login_prompt") == "isolated"
    except (OSError, ValueError, KeyError, TypeError):
        return False
    finally:
        conn.close()


def main():
    if "--window" in sys.argv:
        if not DESKTOP.is_file():
            raise SystemExit("請先執行 Build-Steamer.cmd 建置 Tauri 工作台。")
        subprocess.Popen([str(DESKTOP), "--acceptance"], cwd=ROOT)
        return
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise SystemExit("請先建置 V4 網頁。")
    data = Path(
        os.environ.get("STEAMER_ACCEPTANCE_HOME") or ROOT / ".state" / "acceptance-center"
    ).resolve()
    data.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("STEAMER_ACCEPTANCE_PORT", "8048"))
    os.environ.update(
        STEAMER_WORKSHOP_V4="1",
        STEAMER_V3_PORT=str(port),
        STEAMER_V3_DATA=str(data),
        STEAMER_WORKSHOP_DATABASE=str(data / "workshop.sqlite3"),
        STEAMER_ACCEPTANCE_LOGIN="1",
        STEAMER_ACCEPTANCE_DESKTOP="1" if "--desktop-service" in sys.argv else "0",
    )
    sys.path.insert(0, str(ROOT / "src"))
    url = f"http://127.0.0.1:{port}/#v3/acceptance"
    desktop = "--desktop-service" in sys.argv
    window = "--edge-window" in sys.argv
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            if desktop:
                print("STEAMER_BUSY", flush=True)
                raise SystemExit(2) from None
            if existing_center(port):
                if window:
                    open_window(url, data)
                else:
                    webbrowser.open(url)
                return
            raise SystemExit(f"本機連接埠 {port} 已被占用。請先關閉舊版驗收服務。") from None
        from steamer_card_engine.dashboard.api import create_app

        app = create_app()
        server = WorkbenchServer(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False))
        app.state.workshop_v3_shutdown = lambda: setattr(server, "should_exit", True)
        if desktop:
            server.on_ready = lambda: server.desktop_ready(sock.getsockname()[1])
        else:
            print(f"Steamer  {url}  Ctrl+C to close", flush=True)
        if not desktop and "--no-browser" not in sys.argv:
            server.on_ready = (lambda: server.open_app(url, data)) if window else (lambda: webbrowser.open(url))
        try:
            server.run(sockets=[sock])
            if desktop and not server.started:
                raise SystemExit(1)
        finally:
            if server.window is not None:
                close_window(server.window)


if __name__ == "__main__":
    if "--window" in sys.argv or "--edge-window" in sys.argv:
        # pythonw has no console. Uvicorn still requires file-like streams.
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w")
        if sys.stdout is None:
            sys.stdout = sys.stderr
        try:
            main()
        except (Exception, SystemExit) as exc:
            import ctypes

            reason = (
                str(exc)
                if isinstance(exc, SystemExit) and isinstance(exc.code, str)
                else "請用 Start-Acceptance.cmd 查看服務啟動訊息。"
            )
            ctypes.windll.user32.MessageBoxW(None, reason, "Steamer 驗收中心啟動失敗", 0x10)
            raise
    else:
        main()
