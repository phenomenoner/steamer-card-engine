"""Structured, local-only evidence for the acceptance center."""

from __future__ import annotations
import io
import json
import time
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from html import escape
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from .superpy_contract import RULES

TZ = timezone(timedelta(hours=8))
LABELS = {
    "pass": "通過",
    "missing": "缺證",
    "fail": "失敗",
    "running": "執行中",
    "stopped": "已停止",
    "interrupted": "中斷",
}
FILES = (
    "manifest.json",
    "checks.json",
    "events.jsonl",
    "reconcile.json",
    "summary.html",
    "result.json",
)


class StopRun(Exception):
    pass


def now():
    return datetime.now(TZ).isoformat(timespec="milliseconds")


def save(folder, filename, value):
    path = folder / filename
    temp = path.with_suffix(path.suffix + ".pending")
    temp.write_text(
        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, allow_nan=False),
        encoding="utf8",
    )
    # Windows can briefly deny replacement while the operator polls result.json.
    for delay in (0, 0.01, 0.03, 0.07, 0.15):
        if delay:
            time.sleep(delay)
        try:
            temp.replace(path)
            return
        except PermissionError:
            if delay == 0.15:
                raise


def read(folder, filename):
    return json.loads((folder / filename).read_text(encoding="utf8"))


def fingerprints(folder):
    return {name: sha256((folder / name).read_bytes()).hexdigest() for name in FILES}


def support(folder):
    """Never glob the directory. Never include SDK output, local environment or credentials."""
    hashes = read(folder, "sha256.json")
    if set(hashes) != set(FILES):
        raise ValueError("invalid evidence index")
    result = io.BytesIO()
    with ZipFile(result, "w", ZIP_DEFLATED) as z:
        for name in FILES:
            data = (folder / name).read_bytes()
            if sha256(data).hexdigest() != hashes[name]:
                raise ValueError("evidence changed")
            z.writestr(name, data)
        z.writestr("sha256.json", json.dumps(hashes))
    return result.getvalue()


class Report:
    def __init__(self, folder, mode, owner_stop=None):
        self.folder = folder
        self.owner_stop = owner_stop
        self.started = time.monotonic()
        self.seq = 0
        self.rows = []
        self.reconcile = {"examples": {}}
        self.manifest = {
            "run_id": folder.name,
            "schema": 1,
            "mode": mode,
            "started": now(),
            "contract": RULES,
            "trade_enabled": False,
            "source": {
                p.name: sha256(p.read_bytes()).hexdigest()
                for p in Path(__file__).parent.glob("*.py")
            },
        }
        self.phase = "R0"
        self.message = "準備檢查"
        self.stage("R0", "核對 30 組智慧單與策略代號")

    def stopping(self):
        return (self.owner_stop is not None and self.owner_stop.is_set()) or (self.folder / "stop").exists()

    def guard(self):
        if self.stopping() or time.monotonic() - self.started > 900:
            raise StopRun()

    def event(self, event, **details):
        self.seq += 1
        item = dict(
            run_id=self.folder.name,
            at=now(),
            seq=self.seq,
            phase=self.phase,
            elapsed_ms=int((time.monotonic() - self.started) * 1000),
            event=event,
            **details,
        )
        with (self.folder / "events.jsonl").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n")

    def snapshot(self, status="running"):
        item = dict(
            id=self.folder.name,
            mode=self.manifest["mode"],
            started=self.manifest["started"],
            environment=self.manifest.get("environment"),
            status=status,
            phase=self.phase,
            message=self.message,
            checks=self.rows,
            seq=self.seq,
            updated=now(),
            sdk=self.manifest.get("sdk"),
            trade_enabled=self.manifest["trade_enabled"],
        )
        for key in ("reference", "quote_events", "subscription", "trade"):
            if key in self.reconcile:
                item[key] = self.reconcile[key]
        save(self.folder, "result.json", item)
        return item

    def stage(self, phase, message):
        self.phase, self.message = phase, message
        self.event("stage", message=message)
        save(self.folder, "manifest.json", self.manifest)
        self.snapshot()

    def check(self, key, title, ok, detail, source="fixture"):
        status = "missing" if ok is None else "pass" if ok else "fail"
        row = dict(
            id=key, title=title, status=status, detail=detail, source=source, seq=self.seq + 1
        )
        self.event("check", check=row)
        self.rows.append(row)
        self.snapshot()

    def finish(self, stopped=False):
        status = (
            "stopped"
            if stopped
            else (
                "fail"
                if any(r["status"] == "fail" for r in self.rows)
                else "missing"
                if not self.rows or any(r["status"] == "missing" for r in self.rows)
                else "pass"
            )
        )
        self.message = {
            "stopped": "驗收已停止，保留已取得的證據。",
            "fail": "檢查失敗，請查看紅色項目及事件序號。",
            "missing": "流程結束，仍有缺證項目。",
            "pass": "本輪選定檢查全部通過。",
        }[status]
        self.event("end", status=status)
        self.manifest["finished"] = now()
        save(self.folder, "manifest.json", self.manifest)
        save(self.folder, "checks.json", self.rows)
        save(self.folder, "reconcile.json", self.reconcile)
        body = "".join(
            f"<tr><td>{r['seq']}</td><td>{escape(r['id'])} · {escape(r['title'])}</td><td>{r['source']}</td>"
            f'<td class="{r["status"]}">{LABELS[r["status"]]}</td><td>{escape(r["detail"])}</td></tr>'
            for r in self.rows
        )
        save(
            self.folder,
            "summary.html",
            f"""<!doctype html><html lang="zh-Hant"><meta charset=utf-8>
<title>SuperPy 整合驗收</title><style>body{{font:16px/1.6 system-ui;color:#173254;max-width:1160px;margin:4% auto;padding:1rem}}
td,th{{padding:10px;text-align:left;border-bottom:1px solid #d8e3ef}}table{{border-collapse:collapse}}
.pass{{color:#087454}}.fail{{color:#b92719}}.missing{{color:#985000}}</style>
<h1>SuperPy 整合驗收 · {LABELS[status]}</h1>
<p>{self.manifest["started"]} · {self.folder.name} · {self.manifest.get("environment", "offline")} · {"當次核准的交易驗收" if self.manifest["trade_enabled"] else "禁止交易"}</p>
<p>{self.message} 合成驗證與 SDK 契約不代表實際交易。序號對應 events.jsonl。</p>
<table><tr><th>序號</th><th>檢查</th><th>證據</th><th>結果</th><th>觀察</th></tr>{body}</table></html>""",
        )
        self.snapshot(status)
        save(self.folder, "sha256.json", fingerprints(self.folder))
