"""Ownership tests for the dedicated Windows launcher, without starting a GUI."""

import importlib.util
import os
import socket
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/start_acceptance.py"
spec = importlib.util.spec_from_file_location("acceptance_launcher", SCRIPT)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def test_window_uses_the_native_acceptance_entry(tmp_path, monkeypatch):
    desktop = tmp_path / "steamer-desktop.exe"
    desktop.touch()
    monkeypatch.setattr(launcher, "DESKTOP", desktop)
    monkeypatch.setattr(launcher.sys, "argv", [str(SCRIPT), "--window"])
    launches = []
    monkeypatch.setattr(
        launcher.subprocess, "Popen", lambda args, cwd: launches.append((args, cwd))
    )
    launcher.main()
    assert launches == [([str(desktop), "--acceptance"], launcher.ROOT)]


def test_desktop_busy_port_never_reuses_or_contacts_an_existing_service(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(launcher.sys, "argv", [str(SCRIPT), "--desktop-service"])
    monkeypatch.setattr(launcher, "existing_center", lambda _: pytest.fail("probed foreign port"))
    for key in (
        "STEAMER_WORKSHOP_V4", "STEAMER_V3_PORT", "STEAMER_V3_DATA",
        "STEAMER_WORKSHOP_DATABASE", "STEAMER_ACCEPTANCE_LOGIN",
    ):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("STEAMER_ACCEPTANCE_HOME", str(tmp_path))
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        monkeypatch.setenv("STEAMER_ACCEPTANCE_PORT", str(occupied.getsockname()[1]))
        with pytest.raises(SystemExit) as closed:
            launcher.main()
        assert closed.value.code == 2
        occupied.setblocking(False)
        with pytest.raises(BlockingIOError):
            occupied.accept()
    assert capsys.readouterr().out.strip() == "STEAMER_BUSY"
    assert not list(tmp_path.iterdir())


def test_desktop_owner_pipe_survives_until_last_writer_closes():
    server = launcher.WorkbenchServer(launcher.uvicorn.Config("unused", log_config=None))
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb"), os.fdopen(writer, "wb") as owner:
        watching = threading.Thread(target=server.own_desktop_pipe, args=(reader,), daemon=True)
        watching.start()
        assert watching.is_alive() and not server.should_exit
        owner.close()
        watching.join(3)
        assert not watching.is_alive() and server.should_exit


def test_server_ownership_is_per_window_profile(tmp_path, monkeypatch):
    edge = tmp_path / "Microsoft/Edge/Application/msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.touch()
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    waiting = threading.Event()
    closed = threading.Event()
    stop = threading.Event()
    calls = []

    class App:
        def wait(self):
            waiting.set()
            closed.wait(5)
            return 0

    def launch(args):
        calls.append(args)
        return App()

    class Server(launcher.WorkbenchServer):
        def watch_window(self, process):
            super().watch_window(process)
            stop.set()

    monkeypatch.setattr(launcher.subprocess, "Popen", launch)
    url = "http://127.0.0.1:8048/#v3/acceptance"
    server = Server(launcher.uvicorn.Config("unused", log_config=None))
    try:
        server.open_app(url, tmp_path)
        assert waiting.wait(3) and not server.should_exit
        assert "--user-data-dir=" + str(tmp_path / "app-edge") in calls[0]
        assert "--app=" + url in calls[0] and "--disable-background-mode" in calls[0]
    finally:
        closed.set()
    assert stop.wait(3) and server.should_exit


def test_missing_edge_does_not_leave_a_shared_browser_running(tmp_path, monkeypatch):
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path))
    with pytest.raises(SystemExit, match="Start-Acceptance.cmd"):
        launcher.open_window("http://127.0.0.1:8048", tmp_path)


def test_window_exit_stops_actual_offline_worker_and_releases_the_service(tmp_path, monkeypatch):
    """Only Edge is faked. Uvicorn, app lifetime, file lock, worker and report are real."""
    import json

    from steamer_card_engine.dashboard.api import create_app
    from steamer_card_engine.workshop_v3_store import ServiceLock

    monkeypatch.setenv("STEAMER_ACCEPTANCE_LOGIN", "0")
    app = create_app(
        workshop_database=tmp_path / "local.sqlite3",
        workshop_v3_directory=tmp_path,
        workshop_v4_enabled=True,
    )
    closed = threading.Event()

    class Window:
        def wait(self):
            closed.wait(10)
            return 0

    monkeypatch.setattr(launcher, "open_window", lambda *_: Window())

    class Server(launcher.WorkbenchServer):
        def on_ready(self):
            self.open_app("http://127.0.0.1", tmp_path)
            self.center = app.state.workshop_v3.acceptance
            try:
                run = self.center.start({"mode": "offline"})
                self.folder = self.center.folder(run["active"])
                self.worker = self.center.process
                assert self.worker.poll() is None
            finally:
                closed.set()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
        monkeypatch.setenv("STEAMER_V3_PORT", str(address[1]))
        server = Server(
            launcher.uvicorn.Config(
                app, host=address[0], port=address[1], access_log=False, log_config=None
            )
        )
        server.run(sockets=[sock])
    assert server.should_exit and server.center.closed
    assert server.worker.poll() == 0
    assert app.state.workshop_v3 is None and app.state.workshop_v4 is None
    assert (server.folder / "stop").is_file()
    assert (server.folder / "sha256.json").is_file()
    result = json.loads((server.folder / "result.json").read_text(encoding="utf8"))
    assert result["mode"] == "offline" and result["status"] == "stopped"
    assert result["trade_enabled"] is False
    # Opening the same state must no longer encounter a prior owner.
    with ServiceLock(tmp_path), socket.socket() as reopened:
        reopened.bind(address)
