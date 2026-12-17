"""Foreground TWSE observation. No SDK, account, web service or desktop build."""

import argparse
from datetime import datetime, time, timedelta, timezone
from http.client import HTTPException
import json
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
TZ = timezone(timedelta(hours=8))
START = time(9)
CUTOFF = time(13, 32)
INTERVAL = 30
MAX_REQUESTS = 544
CODES = ("6116", "2845", "2323", "1714", "1312", "2897", "2515", "3049", "1905", "6120", "2330")
FIELDS = "c n d t tlong z b a g f o h l v y u w ex tv ts ps pz s".split()
URL = (
    "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch="
    + quote("|".join(f"tse_{code}.tw" for code in CODES))
    + "&json=1&delay=0&_="
)


def taipei():
    return datetime.now(TZ)


def fetch(stamp, timeout):
    with urlopen(URL + str(int(stamp.timestamp() * 1000)), timeout=timeout) as response:
        return json.loads(response.read(256 * 1024))


def quotes(payload, stamp):
    """Keep only the fixed public fields from one matching response."""
    if not isinstance(payload, dict) or payload.get("rtcode") != "0000":
        raise ValueError
    rows = payload.get("msgArray")
    if not isinstance(rows, list):
        raise ValueError
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("c") not in CODES:
            continue
        code = row["c"]
        instant = datetime.fromtimestamp(int(row["tlong"]) / 1000, TZ)
        if (
            code in result
            or row.get("ex") != "tse"
            or row.get("d") != stamp.strftime("%Y%m%d")
            or instant.date() != stamp.date()
            or row.get("t") != instant.strftime("%H:%M:%S")
        ):
            raise ValueError
        result[code] = {k: row[k] for k in FIELDS if isinstance(row.get(k), (str, int))}
    if len(result) != len(CODES):
        raise ValueError
    return result[CODES[0]], [result[code] for code in CODES[1:]]


def collect(base, *, now=taipei, read=fetch, wait=sleep):
    start = now()
    if start.weekday() >= 5 or not START <= start.time() < CUTOFF:
        raise ValueError("請在交易日台北時間 09:00 至 13:32 前開啟。")
    end = datetime.combine(start.date(), CUTOFF, TZ)
    relative = Path(f"live-acceptance-{start:%Y%m%d}") / "intraday"
    folder = base / relative
    if folder.resolve() != base.resolve() / relative:
        raise ValueError("請檢查錄製目錄。")
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "stop-market").exists():
        print("這天已要求停止收集，未建立新檔。")
        return 1
    path = folder / "twse-market.jsonl"
    bad = ok = total = 0
    stop = False
    reason = "時段結束"
    with path.open("xb") as output:
        print(f"證交所公開行情 · {len(CODES)} 檔 · 每 30 秒一批 · 最晚 13:32 結束")
        print(f"可隨時按 Ctrl+C 停止，另開報告不會中斷收集。\n{path}", flush=True)
        for i in range(MAX_REQUESTS):
            at = now()
            if start.date() != at.date() or not START <= at.time() < CUTOFF:
                break
            if (folder / "stop-market").exists():
                reason = "已要求停止"
                break
            row = dict(index=i, at=at.isoformat(timespec="milliseconds"))
            try:
                payload = read(at, min(19, (end - at).total_seconds()))
                received = now()
                main, peers = quotes(payload, at)
                if received.date() != at.date():
                    raise ValueError
                row.update(
                    quote=main, peers=peers, received=received.isoformat(timespec="milliseconds")
                )
                bad = 0
                ok += 1
            except HTTPError as exc:
                exc.close()
                row["error"] = f"HTTP{exc.code}"
                stop = exc.code in (403, 429)
            except (HTTPException, OSError, ValueError, OverflowError, KeyError, TypeError) as exc:
                row["error"] = type(exc).__name__
            output.write(
                (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
            )
            output.flush()
            total += 1
            if "error" in row:
                bad += 1
            if stop or bad >= 5:
                reason = "服務拒絕" if stop else "連續五次讀取失敗"
                break
            if i + 1 == MAX_REQUESTS:
                reason = "已達取樣上限"
                break
            delay = (min(end, at + timedelta(seconds=INTERVAL)) - now()).total_seconds()
            if delay > 0:
                wait(min(INTERVAL, delay))
    print(f"{reason}。收到完整行情 {ok} 批，共查詢 {total} 次。")
    return 0 if ok and not stop and bad < 5 else 1


def main():
    parser = argparse.ArgumentParser(description="手動收集當日證交所公開快照，不連線券商。")
    parser.parse_args()
    try:
        return collect(ROOT / "runs")
    except FileExistsError:
        print("今天已有公開行情檔，已保留原檔。可直接開啟報告。")
    except ValueError:
        print("請確認錄製目錄，並於交易日台北時間 09:00 至 13:32 前開啟。")
    except OSError:
        print("無法寫入公開行情，請檢查磁碟與資料夾。")
    except KeyboardInterrupt:
        print("已停止。保留所有完整紀錄。")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
