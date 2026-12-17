"""Build a local report from an existing Steamer observation. No SDK or login is needed."""

import argparse
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import uuid

# The desktop command uses -I, which omits the checkout from the import path.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from steamer_card_engine.acceptance_session import canonical_time
from steamer_card_engine.live_plan import Blocked, Plan, TZ, day_preset, step
from steamer_card_engine.live_signals import Feed
from tools.market_replay import reference, replay
from tools.market_tape import NANO, Tape, clock_time

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(__file__).with_name("market_observation_report.html")
SESSION = re.compile(r"superpy-[0-9]{6}-[0-9a-f]{8}")
DATED_RUN = re.compile(r"live-acceptance-([0-9]{8})")


class NoObservation(ValueError):
    """The local collection is empty. No connection should be started implicitly."""


def latest(base, *, public_only=False):
    paths = list(base.glob("live-acceptance-????????/intraday/twse-market.jsonl"))
    if not public_only:
        paths.extend(
            p
            for p in base.glob("live-acceptance-????????/intraday/superpy-*/events.jsonl")
            if SESSION.fullmatch(p.parent.name)
        )
    paths = [
        p.parent
        for p in paths
        if p.is_file()
        and not p.is_symlink()
        and not p.parent.is_symlink()
        and p.resolve().is_relative_to(base.resolve())
        and DATED_RUN.fullmatch(p.relative_to(base).parts[0])
    ]
    if not paths:
        raise NoObservation("尚未找到可用的本機行情。")
    # A same-day SDK capture includes that day's public observations. Never
    # attach yesterday's account, exit or replay to today's public data.
    return max(paths)


def context(tape):
    """Optional, sanitized local evidence bound to this session, never an authority."""
    f = tape.folder.parent / ("context-" + tape.folder.name + ".json")
    if not f.is_file() or f.is_symlink():
        return {}
    raw = f.read_bytes()
    row = json.loads(raw)
    if row.get("session") != tape.folder.name or row.get("day") != tape.day.isoformat():
        tape.issue("context")
        return {}
    checks = row.get("hashes", {})
    recorded = {k for k in checks if k.endswith(".jsonl")}
    if recorded != set(tape.files) or any(
        checks[k]["sha256"] != v.summary()["sha256"] or checks[k]["size"] != v.size
        for k, v in tape.files.items()
    ):
        tape.issue("digest")
        return {}
    result = dict(sha256=sha256(raw).hexdigest())
    # Only aggregate states, public symbols and time labels may reach this report.
    if "opening" in row:
        opening = row["opening"]
        result["opening"] = {
            key: int(opening["counts"].get(key, 0)) for key in ("pass", "missing", "fail")
        }
        result["opening"]["subject"] = (
            opening["subject"] if opening["subject"] in ("2330", "6116") else ""
        )
        result["opening"]["missingChecks"] = [
            key
            for key in opening["missing"]
            if key in ("C07.orders", "C07.fills", "C07.events", "D02.scope")
        ]
    if row.get("release", {}).get("review") is False:
        result["lockedAt"] = clock_time(datetime.fromisoformat(row["release"]["time"]))
    if row.get("exit", {}).get("processesAfter") == 0 and row["exit"]["end"] == tape.stamps.get(
        "ended"
    ):
        result["exitedAt"] = clock_time(datetime.fromisoformat(row["exit"]["observed"]))
    return result


def describe_trades(tape):
    trades = []
    gaps = []
    last = None
    for row in tape.target:
        if row.quote.data_type != 2 or row.quote.simtrade:
            continue
        at = datetime.combine(tape.day, canonical_time(row.stamp), TZ)
        if last is not None:
            seconds = (at - last).total_seconds()
            if seconds > 3:
                gaps.append([clock_time(last), clock_time(at), seconds])
        last = at
        trades.append([clock_time(at), float(row.quote.close), row.quote.volume, row.seq])
    return dict(trades=trades, pauses=gaps)


def freshness(tape, public):
    """Inspect the same age, tick-grid and spread checks once per whole second."""
    config = day_preset(tape.day)
    if (
        tape.errors
        or not config
        or config["symbol"] != "6116"
        or not public.get("low")
        or not tape.target
    ):
        return {}
    plan = Plan.parse(config, tape.day)
    rows = iter(tape.target)
    first = next(rows)
    now = first.wall
    mono = first.mono
    clock = SimpleNamespace(now=lambda: now, mono=lambda: mono / NANO)
    feed = Feed(plan, Decimal(public["low"]), Decimal(public["high"]), clock)
    feed.stream_check = lambda: not tape.errors
    sample_at = now.replace(microsecond=0) + timedelta(seconds=1)
    result = dict(seconds=0, recent=0, tight=0, within=0)
    row = first
    while sample_at <= tape.target[-1].wall:
        while row and row.wall <= sample_at:
            now, mono = row.wall, row.mono
            feed.source.current = (row.entered / NANO, row.stamp)
            feed.receive(row.quote)
            feed.source.current = None
            row = next(rows, None)
        elapsed = (sample_at - now).total_seconds()
        mono += round(elapsed * NANO)
        now = sample_at
        try:
            sample = feed.sample()
        except Blocked:
            return dict(blocked=clock_time(sample_at))
        result["seconds"] += 1
        if sample:
            result["recent"] += 1
            if sample.ask <= step(sample.bid, 1, tape.day):
                result["tight"] += 1
                if Decimal(9) <= sample.ask <= plan.limit and sample.last.price not in (
                    feed.low,
                    feed.high,
                ):
                    result["within"] += 1
        sample_at += timedelta(seconds=1)
    return result


def source_hashes():
    files = [
        Path(__file__),
        TEMPLATE,
        *[ROOT / "tools" / n for n in ("market_replay.py", "market_tape.py")],
        *[
            ROOT / "src" / "steamer_card_engine" / (n + ".py")
            for n in (
                "acceptance_session",
                "live_plan",
                "live_signals",
                "live_rehearsal",
                "live_engine",
                "live_broker",
                "live_journal",
                "live_evidence",
                "live_starwave",
                "taiwan_market",
            )
        ],
    ]
    return {f.name: sha256(f.read_bytes()).hexdigest() for f in files}


def analyze(folder):
    tape = Tape(folder)
    info = context(tape)
    public = reference(folder.parent, tape.day)
    summary = tape.summary()
    result = dict(
        schema=1,
        mode="offline",
        trade_enabled=False,
        generated=datetime.now(TZ).isoformat(timespec="seconds"),
        recording=summary,
        context=info,
        public=public,
        replay=replay(tape, public),
        freshness=freshness(tape, public),
        timeline=describe_trades(tape),
        sources=source_hashes(),
    )
    return result


def save_atomic(path, value):
    if path.is_symlink():
        raise ValueError("不覆寫指向其他檔案的報告。")
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with tmp.open("xb") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def analyze_public(folder):
    match = DATED_RUN.fullmatch(folder.parent.name)
    if folder.name != "intraday" or not match or folder.is_symlink():
        raise ValueError("請指定日期目錄下的 intraday。")
    day = datetime.strptime(match[1], "%Y%m%d").date()
    public = reference(folder, day)
    if "twse-market.jsonl" not in public["sources"]:
        raise ValueError("找不到當日公開行情檔。")
    return dict(
        schema=1,
        mode="public-only",
        trade_enabled=False,
        generated=datetime.now(TZ).isoformat(timespec="seconds"),
        day=day.isoformat(),
        public=public,
        sources=source_hashes(),
    )


def generate(folder, *, public_only=False):
    if folder.name == "twse-market.jsonl":
        folder = folder.parent
    if public_only or folder.name == "intraday":
        data = analyze_public(folder)
        base = folder
        destination = base / "replay-public"
    elif SESSION.fullmatch(folder.name) and not folder.is_symlink():
        data = analyze(folder)
        base = folder.parent
        destination = base / ("replay-" + folder.name)
    else:
        raise ValueError("請指定單次 SuperPy 唯讀錄製目錄。")
    destination.mkdir(exist_ok=True)
    if destination.resolve() != base.resolve() / destination.name or destination.is_symlink():
        raise ValueError("報告必須留在錄製目錄旁。")
    json_text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    encoded = json_text.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    page = TEMPLATE.read_text("utf-8")
    if page.count("__OBSERVATION_JSON__") != 1:
        raise ValueError("報告範本格式不符。")
    page = page.replace("__OBSERVATION_JSON__", encoded)
    save_atomic(destination / "summary.json", (json_text + "\n").encode("utf-8"))
    save_atomic(destination / "index.html", page.encode("utf-8"))
    return destination / "index.html", data


def main():
    parser = argparse.ArgumentParser(description="用本機唯讀錄製檔檢查行情並重播，不登入券商。")
    parser.add_argument("capture", type=Path, nargs="?")
    parser.add_argument("--public-only", action="store_true", help="只讀取證交所公開行情快照")
    parser.add_argument("--open", action="store_true", help="開啟本機 HTML 報告")
    args = parser.parse_args()
    try:
        folder = args.capture or latest(ROOT / "runs", public_only=args.public_only)
        page, data = generate(folder, public_only=args.public_only)
        print(page)
        if data["mode"] == "public-only":
            pub = data["public"]
            print(
                f"日期 {data['day']}  公開查詢 {pub['requests']} 次  有效 {pub['valid']} 次"
                f"  共同區間 {len(pub['common'])} 組"
            )
        else:
            summary = data["recording"]
            print(
                f"日期 {summary['day']}  配對 {sum(s.get('paired', 0) for s in summary['symbols'].values())}"
                f"  異常種類 {len(summary['issues'])}  模擬片段 {len(data['replay'].get('windows', [])) // 2}"
            )
        if args.open:
            os.startfile(str(page.resolve()))
        return 0
    except NoObservation:
        print(
            "找不到符合條件的本機行情。可在交易時段手動執行 "
            "Start-Public-Market-Observation.cmd 收集公開快照，無須登入。",
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, OverflowError) as error:
        print(
            "無法讀取完整行情或產生報告。請核對錄製目錄、磁碟空間和結束狀態。",
            type(error).__name__,
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
