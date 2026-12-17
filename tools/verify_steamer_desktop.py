"""Exercise the built Tauri host on Windows with isolated profiles and no broker session."""

import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

from start_acceptance import DESKTOP, ROOT


def private_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def health(port):
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/api/offline/workshop/v4/health")
        reply = conn.getresponse()
        assert reply.status == 200
        return json.loads(reply.read())
    finally:
        conn.close()


def close_test_window(process):
    """Post the same WM_CLOSE as the title bar, only to our owned native window."""
    import ctypes
    from ctypes import wintypes as w

    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.GetWindowThreadProcessId.restype = w.DWORD
    user.IsWindowVisible.argtypes = [w.HWND]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    user.EnumWindows.argtypes = [callback, w.LPARAM]
    user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    targets = []

    @callback
    def find(hwnd, _):
        pid = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process.pid and user.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(128)
            user.GetWindowTextW(hwnd, title, len(title))
            if title.value.startswith("Steamer · "):
                targets.append(hwnd)
        return True

    user.EnumWindows(find, 0)
    if process.poll() is not None:
        return
    if len(targets) != 1:
        raise RuntimeError("Expected one visible isolated test window")
    pid = w.DWORD()
    user.GetWindowThreadProcessId(targets[0], ctypes.byref(pid))
    if pid.value != process.pid or not user.PostMessageW(targets[0], 0x0010, 0, 0):
        raise RuntimeError("Test window changed before close")


@contextmanager
def isolated_window(temp, port, mode):
    debug_port = private_port()
    assert debug_port != port
    environment = dict(
        os.environ,
        STEAMER_ACCEPTANCE_PORT=str(port),
        STEAMER_ACCEPTANCE_HOME=str(temp / "data"),
        WEBVIEW2_USER_DATA_FOLDER=str(temp / mode),
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=(
            f"--remote-debugging-address=127.0.0.1 --remote-debugging-port={debug_port}"
        ),
    )
    args = [DESKTOP] + (["--acceptance"] if mode == "acceptance" else [])
    process = subprocess.Popen(args, env=environment, cwd=ROOT)
    try:
        yield process, debug_port
    finally:
        if process.poll() is None:
            close_test_window(process)
            process.wait(timeout=30)
            print(f"{mode} closed, code {process.returncode}", flush=True)


def check_ui(mode, port, debug_port, output):
    result = subprocess.run(
        [
            "node", "scripts/desktop-smoke.mjs",
            mode, str(port), str(debug_port), str(output),
        ],
        cwd=ROOT / "frontend",
        capture_output=True, text=True, encoding="utf-8", timeout=210,
    )
    if result.returncode:
        raise RuntimeError(result.stderr[-1500:])
    return json.loads(result.stdout)


def require_released(port):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def verify(output):
    if os.name != "nt" or not DESKTOP.is_file():
        raise SystemExit("Build the Windows desktop first.")
    output.mkdir(parents=True, exist_ok=False)
    results = {}
    with tempfile.TemporaryDirectory(
        prefix="steamer-desktop-", dir=output, ignore_cleanup_errors=True
    ) as directory:
        temp = Path(directory)
        port = private_port()
        with isolated_window(temp, port, "catalog") as (app, debug):
            results["catalog"] = check_ui("catalog", port, debug, output)
            state = health(port)
            assert state["service"] == "steamer-workshop-v4" and state["protocol"] == 4
            assert Path(state["data_directory"]).samefile(temp / "data")
            with isolated_window(temp, port, "busy") as (busy, other_debug):
                results["busy"] = check_ui("busy", port, other_debug, output)
            assert busy.returncode == 1, busy.returncode
            assert app.poll() is None and health(port) == state
        assert app.returncode == 0, app.returncode
        require_released(port)
        results["window_close_released"] = True
        with isolated_window(temp, port, "acceptance") as (app, debug):
            results["acceptance"] = check_ui("acceptance", port, debug, output)
            assert app.wait(timeout=20) == 0
        require_released(port)
        results["service_close_released"] = True
        # WebView2 can still be releasing profile files when its window exits.
        for _ in range(20):
            if not any(temp.glob("*/EBWebView/lockfile")):
                break
            time.sleep(0.1)
    (output / "desktop.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    verify(parser.parse_args().output.resolve())
