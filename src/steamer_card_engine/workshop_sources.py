"""Inputs for the local workshop replay, including read-only SuperPy recordings."""

from collections import Counter
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from .card_program import digest
from .workshop_replay import Dataset, number

TW = timezone(timedelta(hours=8))
RAW_LIMIT = 32 * 1024 * 1024
FRAME_LIMIT = 30_000
SOURCES = {
    "synthetic": ("原本的合成案例", ("conditions", "bubble", "depth"), ()),
    "bubble-demo": ("泡泡出場 Demo 錄檔", ("bubble",), ("STEAMER_WORKSHOP_BUBBLE_CAPTURE",)),
    "depth-demo": ("五檔策略 Demo · 盤中錄檔", ("depth",), ("STEAMER_WORKSHOP_DEPTH_SETUP", "STEAMER_WORKSHOP_DEPTH_CAPTURE")),
    "depth-trial": ("五檔策略 Demo · 試撮錄檔", ("depth",), ("STEAMER_WORKSHOP_DEPTH_SETUP",)),
}


def frame(at, kind, label, **data):
    return {"at": at, "kind": kind, "label": label, **data}


def synthetic(_deck: dict | None = None) -> Dataset:
    universe = (
        {"symbol": "DEMO-A", "reference": 100, "volume": 3100, "eligible": True},
        {"symbol": "DEMO-B", "reference": 70, "volume": 2100, "eligible": True},
        {"symbol": "DEMO-C", "reference": 60, "volume": 1900, "eligible": False},
        {"symbol": "DEMO-D", "reference": 35, "volume": 820, "eligible": True},
    )
    books = {
        "DEMO-A": {"bid": 101, "ask": 102, "support": 101, "bidLots": 1, "bids": [1, 2, 2, 1, 2], "asks": [5, 4, 3, 4, 4]},
        "DEMO-B": {"bid": 69, "ask": 70, "support": 69, "bidLots": 4, "bids": [4, 3, 2, 2, 3], "asks": [2, 3, 1, 1, 2]},
    }
    positions = (
        {"symbol": "DEMO-A", "lots": 2, "basis": 100, "round": "第 1 輪", "origin": "confirmed_fill", "fill_id": "seed-1"},
        {"symbol": "DEMO-B", "lots": 1, "basis": 70, "round": "期初部位", "origin": "opening"},
    )

    def trades(price, lots, **extra):
        return {"DEMO-A": {"price": price, "lots": lots, **extra}, "DEMO-B": {"price": 70, "lots": 3}}

    events = [
        frame("08:45", "pool", "盤前股池資料"),
        frame("09:00", "open", "開盤、庫存回報與第一份五檔",
              books=books, positions=positions, quotes={"DEMO-A": {"price": 102, "lots": 0}, "DEMO-B": {"price": 69, "lots": 0}}),
        frame("09:01", "depth", "第二份五檔", books=books),
        frame("09:02", "depth", "第三份五檔", books=books),
        frame("09:03", "trade", "正式成交與買一更新", quotes=trades(100, 1, bid=99.9)),
        frame("09:04", "trade", "成交價與原委託回報", quotes=trades(103, 3)),
        frame("09:06", "foreign", "同標的其他來源成交"),
        frame("09:07", "trade", "成交價更新", quotes=trades(96, 2)),
        frame("13:20", "trade", "尾盤第一段行情", quotes=trades(98, 2)),
        frame("13:23", "trade", "尾盤盤中行情", quotes=trades(98, 2)),
        frame("13:27", "trade", "尾盤最終行情", quotes=trades(99, 2)),
        frame("13:30", "close", "示範交易日收盤"),
    ]
    return Dataset("synthetic", SOURCES["synthetic"][0], "synthetic", digest({"universe": universe, "frames": events}),
                   "2026-12-09", universe, tuple(events), dict(Counter(row["kind"] for row in events)),
                   "內建合成行情、回報與紙上部位。")


def timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("capture time must include an offset")
    return stamp.astimezone(TW)


def capture(path: Path):
    with path.open("rb") as handle:
        raw = handle.read(RAW_LIMIT + 1)
    if len(raw) > RAW_LIMIT:
        raise ValueError("錄檔超過 32 MiB；請指定同一錄製工作階段的較小錄檔。")
    rows = [json.loads(line) for line in raw.decode("utf-8-sig").splitlines() if line.strip()]
    starts = [row for row in rows if row["topic"] == "session_start"]
    if len(starts) != 1 or starts[0]["payload"].get("quote_source") != "live_raw":
        raise ValueError("需要一份宣告為 live_raw 的單一 Demo 工作階段錄檔。")
    session = starts[0]["session"]
    last_seq = 0
    for row in rows:
        if row["session"] != session or type(row["seq"]) is not int or row["seq"] <= last_seq:
            raise ValueError("來源含多個 session 或順序不完整。")
        last_seq = row["seq"]
    return sha256(raw).hexdigest(), rows


def trade(payload):
    stamp = timestamp(payload["at"])
    if not time(9) <= stamp.time() <= time(13, 30):
        return None
    quantity = payload["trade_shares"]
    price = number(payload["last"])
    if type(quantity) is not int or not 0 <= quantity <= 1_000_000_000 or price <= 0:
        return None
    quote = {"price": str(price), "lots": quantity // 1000}
    bid = payload.get("bid")
    if bid is not None and number(bid) > 0:
        quote["bid"] = str(number(bid))
    if type(payload.get("bid_shares")) is int:
        quote["bidLots"] = max(0, payload["bid_shares"] // 1000)
    return stamp, quote


def bubble_recording(path: Path) -> Dataset:
    origin, rows = capture(path)
    dates = set()
    observations = []
    source_symbol = None
    counts = Counter()
    last = None
    for row in rows:
        if row["topic"] != "accepted_trade":
            continue
        counts["錄檔成交"] += 1
        payload = row["payload"]
        value = trade(payload)
        if value is None:
            continue
        stamp, quote = value
        dates.add(stamp.date())
        if source_symbol is None:
            source_symbol = payload["symbol"]
        if payload["symbol"] != source_symbol:
            counts["其他標的"] += 1
            continue
        if last and stamp < last:
            counts["成交時序已略過"] += 1
            continue
        last = stamp
        observations.append((stamp, quote))
    if not observations or len(dates) != 1:
        raise ValueError("泡泡錄檔需有同一交易日可用的 accepted_trade。")
    first, seed = observations[0]
    events = [frame(first.strftime("%H:%M:%S.%f"), "open", "合成帳本期初配置",
                    positions=[{"symbol": "錄檔-A", "lots": 2, "basis": seed["price"], "round": "錄檔演練第 1 輪",
                                "origin": "opening"}])]
    for stamp, quote in observations:
        events.append(frame(stamp.strftime("%H:%M:%S.%f"), "trade", "泡泡出場 · 錄檔正式成交",
                            quotes={"錄檔-A": quote}))
    events.append(frame(events[-1]["at"], "end", "泡泡出場 · 錄檔結束"))
    counts["採用成交"] = len(observations)
    return Dataset("bubble-demo", SOURCES["bubble-demo"][0], "recorded_input", origin,
                   first.date().isoformat(), (), tuple(events), dict(counts),
                   "錄檔第一檔的正式成交；紙上起始部位為 2 張，成本取首筆成交價。")


def board(raw):
    books = {}
    for side in ("bid", "ask"):
        prices, volumes = raw[f"{side}_prices"], raw[f"{side}_volumes"]
        if not isinstance(prices, list) or not isinstance(volumes, list) or len(prices) != 5 or len(volumes) != 5:
            raise ValueError("five paired levels are required")
        quotes = []
        pad = False
        for raw_price, quantity in zip(prices, volumes, strict=True):
            price = number(raw_price)
            if type(quantity) is not int or quantity < 0 or price < 0:
                raise ValueError("invalid book level")
            if not quantity and not price:
                pad = True
                continue
            if not quantity or pad:
                raise ValueError("invalid book quantity or padding")
            quotes.append((price, quantity))
        plural = "bids" if side == "bid" else "asks"
        books[plural] = [quantity for _, quantity in quotes]
        books[side] = str(quotes[0][0]) if quotes and quotes[0][0] else None
    return {**books, "bidLots": 0}


def depth_recording(setup_path: Path, tape_path: Path | None) -> Dataset:
    setup_hash, setup_rows = capture(setup_path)
    tape_hash, rows = capture(tape_path) if tape_path else (setup_hash, setup_rows)
    setup = next((row for row in setup_rows if row["topic"] == "strategy_setup" and
                  row["payload"].get("universe") and row["payload"].get("metadata")), None)
    if setup is None:
        raise ValueError("找不到已錄製的五檔選股股池及資格資料。")
    ready = timestamp(setup["received_at"])
    day = ready.date().isoformat()
    pool = setup["payload"]
    aliases = {symbol: f"DEMO-R{index + 1:02}" for index, symbol in enumerate(pool["universe"])}
    universe = []
    for symbol, alias in aliases.items():
        item = pool["metadata"].get(symbol, {})
        if item.get("day") != day or item.get("reference") is None or item.get("turnover") is None:
            continue
        turnover = item["turnover"]
        if not isinstance(turnover, list) or not turnover:
            continue
        reference = number(item["reference"])
        volume = median([number(value) for value in turnover[-20:]])
        if not (reference > 0 and volume >= 0):
            continue
        universe.append({"symbol": alias, "reference": str(reference), "volume": str(volume),
                         "eligible": item.get("sell_first") is True and item.get("restricted") is False})
    if not universe:
        raise ValueError("五檔選股錄檔未提供同日可用的資格資料。")
    events = [frame(ready.strftime("%H:%M:%S.%f"), "pool", "五檔錄檔 · 選股資料到達")]
    counts = Counter()
    current_generation = None
    last_book = {}
    last_trade = {}
    last_seen = ready
    for row in rows:
        topic, payload = row["topic"], row["payload"]
        if topic not in ("sdk_raw_quote", "accepted_trade"):
            continue
        arrived = timestamp(row["received_at"])
        if arrived.date() != ready.date():
            raise ValueError("選股資料和五檔行情必須屬於同一交易日。")
        if arrived < ready:
            counts["股池建立前已略過"] += 1
            continue
        if arrived < last_seen:
            counts["接收時序已略過"] += 1
            continue
        last_seen = arrived
        at = arrived.strftime("%H:%M:%S.%f")
        if topic == "accepted_trade":
            value = trade(payload)
            alias = aliases.get(payload.get("symbol"))
            if not value or not alias:
                continue
            observed, quote = value
            if alias in last_trade and observed <= last_trade[alias]:
                counts["過期／重複成交已略過"] += 1
                continue
            if not timedelta(0) <= arrived - observed <= timedelta(seconds=6):
                counts["過期／重複成交已略過"] += 1
                continue
            last_trade[alias] = observed
            events.append(frame(at, "trade", "五檔錄檔 · 正式逐筆成交", quotes={alias: quote}))
            counts["採用成交"] += 1
        else:
            raw = payload["raw"]
            if type(raw.get("data_type")) is not int or raw["data_type"] != 1:
                counts["非五檔更新"] += 1
                continue
            counts["錄檔五檔"] += 1
            remarks = raw.get("status_remarks")
            if type(remarks) is not int or type(raw.get("simtrade")) is not int or raw["simtrade"] or remarks & 128:
                counts["試撮／狀態不明已排除"] += 1
                continue
            alias = aliases.get(raw.get("symbol"))
            if raw.get("exchange") not in ("TWSE", "OTC") or not alias:
                counts["非整股股池行情已排除"] += 1
                continue
            try:
                observed = datetime.combine(ready.date(), time.fromisoformat(raw["datetime"]), TW)
                if not time(9) <= observed.time() <= time(13, 30) or not timedelta(0) <= arrived - observed <= timedelta(seconds=6):
                    raise ValueError("book outside the regular session or too old")
                valid = board(raw)
            except (KeyError, ValueError, TypeError):
                counts["盤別、資料時效或五檔格式不合"] += 1
                continue
            generation = payload.get("generation")
            if type(generation) is not int:
                raise ValueError("錄檔缺少行情連線世代。")
            if current_generation is not None and generation < current_generation:
                counts["較早連線世代已略過"] += 1
                continue
            if current_generation is not None and generation > current_generation:
                last_book.clear()
                last_trade.clear()
                events.append(frame(at, "reset", "錄檔連線世代更換", generation=generation))
            current_generation = generation
            if alias in last_book and observed < last_book[alias]:
                counts["五檔時序已略過"] += 1
                continue
            if last_book.get(alias) == observed:
                counts["同標的同時間五檔已略過"] += 1
                continue
            last_book[alias] = observed
            if valid["bid"] is None or valid["ask"] is None:
                counts["單邊、市價首檔或無有效對手價"] += 1
            events.append(frame(at, "depth", "五檔錄檔 · 整股五檔更新", books={alias: valid}))
            counts["採用五檔"] += 1
        if len(events) >= FRAME_LIMIT:
            raise ValueError("錄檔投影超過 30,000 個可用事件。")
    if not counts["錄檔五檔"]:
        raise ValueError("錄檔沒有可檢查的股池後五檔事件。")
    events.append(frame(last_seen.strftime("%H:%M:%S.%f"), "end", "五檔錄檔 · 資料結束"))
    source = "depth-demo" if tape_path else "depth-trial"
    source_hash = digest({"setup": setup_hash, "tape": tape_hash}) if tape_path else setup_hash
    return Dataset(source, SOURCES[source][0], "recorded_input", source_hash, day,
                   tuple(universe), tuple(events), dict(counts),
                   "沿用同交易日錄製的資格及股池，以最近 20 筆成交額中位數排序，再使用五檔及已接受成交。試撮不進入評分，委託為紙上結果。")


def dataset_for(source: str, decks: dict, paths: tuple[Path, ...]) -> Dataset:
    if source == "synthetic":
        return synthetic()
    if source == "bubble-demo":
        return bubble_recording(paths[0])
    return depth_recording(paths[0], paths[1] if source == "depth-demo" else None)
