"""One process per run. Trading requires a separate, one-shot native approval."""

import sys
import os
import threading
from pathlib import Path
from .acceptance_report import Report, StopRun
from . import acceptance_cases as cases
from .live_plan import Blocked


def watch_owner(fd, folder, signal=None):
    try:
        os.read(fd, 1)
    finally:
        if signal is not None:
            signal.set()
        try:
            (folder / "stop").touch()
        except OSError:
            pass


def run(folder, mode, owner_stop=None):
    trading = mode in ("trade", "recover")
    if trading and (not (folder / "request.json").is_file()
                    or os.environ.get("STEAMER_ACCEPTANCE_DESKTOP") != "1"):
        raise ValueError("native approval required")
    if mode not in ("offline", "readonly") and not trading:
        raise ValueError("unknown mode")
    r = Report(folder, mode, owner_stop)
    stopped = False
    proof = None
    try:
        req = cases.replay(r)
        r.stage("R2", "檢查重送、復原、資金保留與模擬改撤")
        cases.recovery(r)
        cases.boundaries(r)
        r.stage("R2", "以合成回報核對跨帳戶歸屬、重複成交及漏報")
        cases.report_fixtures(r)
        r.stage("R2", "從三個不同時間點交由新程序接續策略")
        cases.process_recovery(r)
        r.guard()
        ready = cases.contract_check(r, req)
        r.guard()
        if mode == "readonly" or trading:
            if not ready or any(c["status"] != "pass" for c in r.rows):
                r.check(
                    "C01.session",
                    "登入前檢查",
                    None,
                    "離線基線或 SDK 契約未通過，已阻擋登入。",
                    "sdk",
                )
            elif trading:
                from .live_session import session
                import kgisuperpy as sdk

                proof = session(r, sdk)
            else:
                from .acceptance_session import manual_session
                import kgisuperpy as sdk

                manual_session(r, sdk)
        r.guard()
    except StopRun:
        stopped = not any(c["status"] == "fail" for c in r.rows)
    except Blocked as exc:
        r.check("R3.blocked", "已停止交易流程", False, str(exc), "session")
    except (Exception, SystemExit) as exc:
        # Store exception locations, never raw API messages, argument values or tracebacks.
        trace = exc.__traceback__
        frames = []
        while trace:
            code = trace.tb_frame.f_code
            if Path(code.co_filename).parent == Path(__file__).parent:
                frames.append([Path(code.co_filename).name, code.co_name, trace.tb_lineno])
            trace = trace.tb_next
        kind = type(exc).__name__ if type(exc).__module__ == "builtins" else "ExternalError"
        r.event("error", category=kind, frames=frames)
        r.check(
            "run.error",
            "驗收未能完成",
            False,
            f"{r.message} · {kind}。請依事件序號檢查前一步及環境。",
            "session" if r.phase in ("R1", "R3") else "local",
        )
    r.finish(stopped)
    if proof and not stopped and all(c["status"] == "pass" for c in r.rows):
        from .live_journal import ledger

        with ledger() as db:
            db.qualify(folder.name, *proof)


if __name__ == "__main__":
    owner_stop = None
    if sys.argv[2] in ("trade", "recover"):
        owner_stop = threading.Event()
        threading.Thread(target=watch_owner, args=(sys.stdin.fileno(), Path(sys.argv[1]), owner_stop),
                         daemon=True).start()

    if sys.argv[2] == "offline":

        def offline(event, args):
            if event == "socket.connect":
                raise OSError("offline")

        sys.addaudithook(offline)
    run(Path(sys.argv[1]), sys.argv[2], owner_stop)
