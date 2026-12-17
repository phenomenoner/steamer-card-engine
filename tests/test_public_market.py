"""Exercise collection, file handoff and local reports with no live connections."""

from datetime import datetime, timedelta
import hashlib
import io
import json
import sys
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

from tools import analyze_market_observation as analysis
from tools import record_public_market as recorder


DAY = datetime(2026, 12, 10, 10, tzinfo=recorder.TZ)


class Clock:
    def __init__(self, at=DAY):
        self.at = at
        self.delays = []

    def now(self):
        return self.at

    def wait(self, seconds):
        assert 0 < seconds <= recorder.INTERVAL
        self.delays.append(seconds)
        self.at += timedelta(seconds=seconds)


def payload(at):
    rows = [
        dict(
            c=code,
            n="sample",
            ex="tse",
            d=at.strftime("%Y%m%d"),
            t=at.strftime("%H:%M:%S"),
            tlong=str(int(at.timestamp() * 1000)),
            v="15",
            b="11.0000_",
            a="11.0500_",
            g="5_",
            f="1_",
            w="9.95",
            y="11.05",
            u="12.15",
            ignored="do-not-retain",
        )
        for code in reversed(recorder.CODES)
    ]
    return dict(rtcode="0000", msgArray=rows, ignored="do-not-retain")


def record(base, clock, read):
    return recorder.collect(base, now=clock.now, read=read, wait=clock.wait)


def journal(base, date="20261210"):
    return base / ("live-acceptance-" + date) / "intraday" / "twse-market.jsonl"


def test_fixed_request_and_no_unexpected_fields(monkeypatch):
    def response(url, timeout):
        parsed = urlparse(url)
        assert (parsed.scheme, parsed.netloc, parsed.path) == (
            "https",
            "mis.twse.com.tw",
            "/stock/api/getStockInfo.jsp",
        )
        params = parse_qs(parsed.query)
        assert params["ex_ch"] == ["|".join(f"tse_{k}.tw" for k in recorder.CODES)]
        assert params["_"] == [str(int(DAY.timestamp() * 1000))] and timeout == 19
        return io.BytesIO(json.dumps(payload(DAY)).encode())

    monkeypatch.setattr(recorder, "urlopen", response)
    q, peers = recorder.quotes(recorder.fetch(DAY, 19), DAY)
    assert [q["c"]] + [p["c"] for p in peers] == list(recorder.CODES)
    assert "do-not-retain" not in json.dumps([q, peers])


@pytest.mark.parametrize("bad", ["duplicate", "missing", "yesterday", "clock", "exchange", "code"])
def test_mixed_or_incomplete_batch_is_excluded(bad):
    p = payload(DAY)
    rows = p["msgArray"]
    if bad == "duplicate":
        rows.append(rows[1])
    elif bad == "missing":
        rows.pop()
    elif bad == "yesterday":
        rows[0]["d"] = "20261209"
    elif bad == "clock":
        rows[0]["t"] = "10:00:01"
    elif bad == "exchange":
        rows[0]["ex"] = "otc"
    else:
        p["rtcode"] = "5000"
    with pytest.raises(ValueError):
        recorder.quotes(p, DAY)


def test_reports_while_writing_and_no_duplicate_collector(tmp_path, monkeypatch):
    clock = Clock()
    path = journal(tmp_path)

    def no_sdk(*args):
        pytest.fail("attempted SDK replay")

    monkeypatch.setattr(analysis, "Tape", no_sdk)
    calls = []

    def receive(at, timeout):
        calls.append(at)
        if len(calls) == 2:
            # First record is already visible while the writer still owns the file.
            original = path.read_bytes()
            with pytest.raises(FileExistsError):
                record(tmp_path, clock, no_sdk)
            page, result = analysis.generate(analysis.latest(tmp_path))
            assert page.parent.name == "replay-public"
            assert result["mode"] == "public-only" and result["trade_enabled"] is False
            assert not {"recording", "replay", "context", "freshness", "timeline"}.intersection(
                result
            )
            assert result["public"]["valid"] == 1
            assert path.read_bytes() == original
        if len(calls) == 11:
            (path.parent / "stop-market").touch()
        return payload(at)

    assert record(tmp_path, clock, receive) == 0
    assert len(calls) == 11 and calls[1] - calls[0] == timedelta(seconds=30)
    whole = path.read_bytes()
    assert len(whole.splitlines()) == 11
    partial = b'{"index":11,"quote":'
    with path.open("ab") as writer:
        writer.write(partial)
        writer.flush()
        page, result = analysis.generate(path, public_only=True)
        source = result["public"]["sources"][path.name]
        assert source["partialBytes"] == len(partial)
        assert source["sha256"] == hashlib.sha256(whole).hexdigest()
        assert len(result["public"]["common"]) == 1
        assert result["public"]["valid"] == 11
        assert path.read_bytes() == whole + partial and "do-not-retain" not in page.read_text(
            "utf-8"
        )
        assert json.loads((page.parent / "summary.json").read_bytes())["mode"] == "public-only"


@pytest.mark.parametrize("http,n", [(403, 1), (429, 1), (503, 5), (None, 5)])
def test_public_errors_are_bounded_and_do_not_copy_body(tmp_path, http, n):
    clock = Clock()

    def reject(at, timeout):
        if http:
            raise HTTPError("", http, "sensitive", {}, io.BytesIO(b"sensitive"))
        raise TimeoutError("sensitive")

    assert record(tmp_path, clock, reject) == 1
    rows = journal(tmp_path).read_text("utf-8")
    assert len(rows.splitlines()) == n and len(clock.delays) == n - 1
    assert "sensitive" not in rows
    assert analysis.generate(journal(tmp_path))[1]["public"]["valid"] == 0


def test_uses_taipei_deadline_and_never_runs_after_close(tmp_path):
    clock = Clock(DAY.replace(hour=13, minute=31, second=22))
    timeouts = []

    def receive(at, timeout):
        timeouts.append(timeout)
        return payload(at)

    assert record(tmp_path, clock, receive) == 0
    assert timeouts == [19, 8] and clock.delays == [30, 8]
    assert clock.at.time() == recorder.CUTOFF
    for when in (DAY.replace(hour=8), DAY.replace(day=19), clock.at):
        with pytest.raises(ValueError):
            record(tmp_path, Clock(when), receive)
    assert len(timeouts) == 2


def test_selects_same_day_sdk_but_never_borrows_prior_session_or_limits(tmp_path):
    older = journal(tmp_path)
    older.parent.mkdir(parents=True)
    older.touch()
    session = older.parent / "superpy-121212-1234abcd"
    session.mkdir()
    (session / "events.jsonl").touch()
    assert analysis.latest(tmp_path) == session
    assert analysis.latest(tmp_path, public_only=True) == older.parent
    date = DAY + timedelta(days=4)
    newer = journal(tmp_path, date.strftime("%Y%m%d"))
    newer.parent.mkdir(parents=True)
    q, peers = recorder.quotes(payload(date), date)
    row = dict(quote=q, peers=peers, received=date.isoformat())
    newer.write_text(json.dumps(row) + "\n", "utf-8")
    assert analysis.latest(tmp_path) == newer.parent
    page, data = analysis.generate(newer.parent)
    assert data["day"] == date.date().isoformat() and data["public"]["priceLimit"] is None
    assert data["public"]["peers"]["6116"]["inRange"] is None
    assert "superpy-121212-1234abcd" not in page.read_text("utf-8")
    assert set(data["public"]["sources"]) == {"twse-market.jsonl"}
    with pytest.raises(ValueError):
        analysis.generate(session, public_only=True)


def test_cli_reports_missing_data_and_only_opens_an_existing_local_report(
    tmp_path, monkeypatch, capsys
):
    launched = []
    monkeypatch.setattr(analysis, "ROOT", tmp_path)
    monkeypatch.setattr(analysis, "source_hashes", lambda: {})
    monkeypatch.setattr(analysis.os, "startfile", launched.append, raising=False)
    monkeypatch.setattr(sys, "argv", ["analyze_market_observation.py", "--public-only", "--open"])
    assert analysis.main() == 1
    assert "Start-Public-Market-Observation.cmd" in capsys.readouterr().err
    assert not launched and not (tmp_path / "runs").exists()
    p = journal(tmp_path / "runs")
    p.parent.mkdir(parents=True)
    p.write_bytes(b'{"index":0,"error":"TimeoutError"}\n')
    assert analysis.main() == 0
    assert launched == [str(p.parent / "replay-public" / "index.html")]
    assert (p.parent / "replay-public" / "index.html").is_file()


def test_market_stop_and_interruption_do_not_trigger_reconnect_or_replace_data(tmp_path):
    clock = Clock()
    path = journal(tmp_path)

    def interrupted(at, timeout):
        if at > DAY:
            raise KeyboardInterrupt
        return payload(at)

    with pytest.raises(KeyboardInterrupt):
        record(tmp_path, clock, interrupted)
    original = path.read_bytes()
    assert len(original.splitlines()) == 1
    with pytest.raises(FileExistsError):
        record(tmp_path, clock, interrupted)
    assert path.read_bytes() == original
    next_clock = Clock(DAY + timedelta(days=1))
    next_path = journal(tmp_path, "20261211")
    next_path.parent.mkdir(parents=True)
    (next_path.parent / "stop-market").touch()
    assert record(tmp_path, next_clock, interrupted) == 1 and not next_path.exists()


def test_finite_request_limit_survives_a_stalled_clock(tmp_path, monkeypatch):
    assert recorder.MAX_REQUESTS == 544
    monkeypatch.setattr(recorder, "MAX_REQUESTS", 3)
    result = recorder.collect(
        tmp_path, now=lambda: DAY, read=lambda at, timeout: payload(at), wait=lambda n: None
    )
    assert result == 0 and len(journal(tmp_path).read_bytes().splitlines()) == 3
