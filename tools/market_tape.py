"""Read the append-only Steamer market recording. Never import or log into the SDK."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import zip_longest
import json
from math import ceil
from pathlib import Path
import re
from types import SimpleNamespace

from steamer_card_engine.acceptance_session import canonical_time
from steamer_card_engine.live_plan import TZ, step
from steamer_card_engine.live_starwave import _validate_time

TARGET = "6116"
CONTROL = "2330"
SYMBOLS = (TARGET, CONTROL)
NANO = 1_000_000_000
SECOND = timedelta(seconds=1)
RAW = {"Ingress": "native", "SWQuote": "raw", "QuoteTick": "tick"}
STREAMS = {"Ingress": "ingress", "SWQuote": "quotes", "QuoteTick": "value-ticks"}


def from_ns(value):
    # Avoid float rounding at second and midnight boundaries.
    secs, ns = divmod(value, NANO)
    return datetime.fromtimestamp(secs, TZ).replace(microsecond=ns // 1000)


def clock_time(when):
    return when.strftime("%H:%M:%S.%f")[:-3]


def distribution(values):
    if not values:
        return {}
    seq = sorted(values)
    return {
        label: round(seq[max(0, ceil(len(seq) * q) - 1)], 4)
        for label, q in (("min", 0), ("p50", 0.5), ("p95", 0.95), ("p99", 0.99), ("max", 1))
    }


def market_price(value):
    if isinstance(value, bool):
        raise ValueError
    result = Decimal(str(value))
    if not result.is_finite() or not 0 < result < 1_000_000:
        raise ValueError
    return result


class FileSlice:
    """Only hash and consume whole newline-terminated records in a fixed local prefix."""

    def __init__(self, path):
        self.path = path
        self.end = path.stat().st_size
        self.size = self.partial = self.invalid = self.count = 0
        self.hash = sha256()

    def read(self):
        with self.path.open("rb") as stream:
            while self.size < self.end:
                line = stream.readline(self.end - self.size)
                if not line.endswith(b"\n"):
                    self.partial = self.end - self.size
                    break
                self.size += len(line)
                self.hash.update(line)
                self.count += 1
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    self.invalid += 1
                    continue
                yield row

    def summary(self):
        return dict(
            bytes=self.size,
            sha256=self.hash.hexdigest(),
            lines=self.count,
            partialBytes=self.partial,
            invalidLines=self.invalid,
        )


@dataclass(frozen=True, slots=True)
class MarketEvent:
    """A paired SDK public delivery, with the first observable Python callback timestamp."""

    seq: int
    wall: datetime
    mono: int
    entered: int
    stamp: str
    quote: SimpleNamespace


class TradeActivity:
    """Compare paired prints in complete, common Taipei-time slots. No fill inference."""

    width = timedelta(seconds=3)

    def __init__(self):
        self.first = {}
        self.last = {}
        self.slots = {symbol: {} for symbol in SYMBOLS}

    def floor(self, at):
        return at.replace(second=at.second - at.second % self.width.seconds, microsecond=0)

    def add(self, symbol, at, delivered):
        # Keep only one state per clock slot even for the high-volume control.
        self.first.setdefault(symbol, max(at, delivered))
        self.last[symbol] = min(at, delivered)
        start = self.floor(at)
        state = 2 if start <= delivered < start + self.width else 1
        slots = self.slots[symbol]
        slots[start] = max(state, slots.get(start, 0))

    def summary(self):
        if not all(s in self.first for s in SYMBOLS):
            return None
        left = max(self.first.values())
        begin = self.floor(left)
        if begin < left:
            begin += self.width
        end = self.floor(min(self.last.values()))
        count = (end - begin) // self.width
        if count <= 0:
            return None
        symbols = {}
        for code, slots in self.slots.items():
            states = "".join(str(slots.get(begin + i * self.width, 0)) for i in range(count))
            symbols[code] = dict(
                states=states,
                withTrade=count - states.count("0"),
                sameSlot=states.count("2"),
            )
        return dict(
            start=clock_time(begin),
            end=clock_time(end),
            seconds=self.width.seconds,
            count=count,
            symbols=symbols,
        )


class Tape:
    """Keep the target in RAM for replay. Stream the control through the same checks."""

    def __init__(self, directory):
        self.folder = Path(directory)
        self.files = {}
        self.errors = Counter()
        self.examples = {}
        self.target = []
        self.by_symbol = {s: Counter() for s in SYMBOLS}
        self.activity = TradeActivity()
        self.intervals = defaultdict(lambda: defaultdict(Counter))
        self.delays = {s: defaultdict(list) for s in SYMBOLS}
        self.last = {}
        self.first = {}
        self.max_pending = 0
        self.end = None
        self.start = None
        self.cut = None
        self.value = Counter()
        self.value_errors = Counter()
        self.acks = Counter()
        self.counts = Counter()
        self.stamps = {}
        self.channel_end = []
        self._events()
        self._data()

    def issue(self, code, seq=0):
        self.errors[code] += 1
        self.examples.setdefault(code, seq)

    def input(self, path):
        if path.is_symlink() or path.resolve().parent != self.folder.resolve():
            raise ValueError("錄製輸入必須是同一個目錄的本機檔案。")
        part = FileSlice(path)
        self.files[path.name] = part
        return part

    def _events(self):
        events = self.input(self.folder / "events.jsonl")
        seen = Counter()
        self.logout = False
        self.ended = False
        self.reason = "recording"
        self.final_stats = None
        self.first_stats = None
        self.last_stats = None
        self.heartbeat_gap = 0.0
        self.active = False
        self.meta = {}
        self.local_ticks = []
        self.value_requested = False
        self.duration = None
        for row in events.read():
            kind = row.get("kind")
            seen[kind] += 1
            if kind == "start":
                if (
                    row.get("trade_enabled") is not False
                    or row.get("mode") != "production-readonly"
                    or tuple(row.get("symbols", [])) != SYMBOLS
                ):
                    raise ValueError("不是指定兩檔的唯讀錄製。")
                self.day = date.fromisoformat(row["day"])
                self.value_requested = row.get("include_value", True) is True
                self.duration = row.get("minutes")
                self.meta = {
                    k: row[k]
                    for k in ("tool", "observer", "recorder")
                    if re.fullmatch("[a-f0-9]{64}", str(row.get(k, "")))
                }
                self.stamps["start"] = row["at"]
            elif kind in {"login", "loading", "online", "subscribed", "capture_end", "ended"}:
                self.stamps[kind] = row["at"]
            if kind == "online":
                if row.get("sdk") != "2.1.4":
                    self.issue("sdk")
                self.active = True
            elif kind == "subscribed":
                if set(row["symbols"]) != set(SYMBOLS):
                    self.issue("raw_subscription")
                self.local_ticks = sorted(set(row.get("ticks", ())) & set(SYMBOLS))
            elif kind == "event":
                channel = row.get("channel")
                code = row.get("code")
                status = row.get("status", "")
                if channel == "raw":
                    if (code, status) in {("UNSUBSCRIBE_OK", "SW000"), ("DISCONNECTED", "SW001")}:
                        self.channel_end.append((code, row.get("seq_ns")))
                    elif code == "SUBSCRIBE_OK" and status == "SW000":
                        self.acks["raw"] += 1
                    elif (
                        code not in ("CONNECTED", "LOGIN_OK", "UNSUBSCRIBE_OK") or status != "SW000"
                    ):
                        self.issue("raw_event")
                    elif code in ("CONNECTED", "LOGIN_OK"):
                        self.acks[code] += 1
                        if self.acks[code] > 1:
                            self.issue("raw_reconnect")
                elif channel == "value":
                    if code == "SUBSCRIBE_OK":
                        self.acks["value"] += 1
                    elif code not in ("CONNECTED", "LOGIN_OK", "UNSUBSCRIBE_OK"):
                        # Status codes only. Do not persist server text or arbitrary identifiers.
                        known = (
                            "QUOTE_SERVER_TOO_MANY_CONNECTIONS",
                            "QUOTE_SERVER_NO_PERMISSION_SUBSCRIPTION",
                            "QUOTE_WS_DISCONNECTED",
                        )
                        self.value_errors[status if status in known else "OTHER"] += 1
            elif kind in ("stats", "capture_end"):
                if kind == "stats" and self.channel_end:
                    self.issue("raw_interrupted")
                if self.first_stats is None:
                    self.first_stats = row
                if self.last_stats:
                    gap = (row["mono_ns"] - self.last_stats["mono_ns"]) / NANO
                    self.heartbeat_gap = max(self.heartbeat_gap, gap)
                    if gap < 0:
                        self.issue("clock")
                self.last_stats = row
                if kind == "capture_end":
                    self.final_stats = row
                    if row.get("interrupted_before_stop"):
                        self.issue("raw_interrupted")
                    if row.get("writer_alive") is not False:
                        self.issue("writer")
                for flag in ("uncertain", "disk_error", "disconnected", "lost_events"):
                    if flag == "disconnected" and kind == "capture_end":
                        continue
                    if row.get(flag) is not False and not self.errors[flag]:
                        self.issue(flag)
                if row.get("ingress_errors") != 0 and not self.errors["ingress_errors"]:
                    self.issue("ingress_errors")
                for channel in ("raw", "native", "tick"):
                    for label in ("copy_errors", "dropped"):
                        if row[channel].get(label, 0):
                            key = f"{channel}_{label}"
                            counter = self.value_errors if channel == "tick" else self.errors
                            counter[key] = max(counter[key], row[channel][label])
            elif kind in ("no_ingress", "error", "interrupted"):
                self.issue(kind)
            elif kind == "value_unavailable":
                self.value_errors[kind] += 1
            elif kind == "unsubscribe_failed":
                if row.get("channel") == "value":
                    self.value_errors[kind] += 1
                else:
                    self.issue(kind)
            elif kind == "ended":
                self.ended = True
                self.logout = row.get("logout") is True
                self.reason = (
                    row.get("reason")
                    if row.get("reason")
                    in (
                        "market_end",
                        "duration",
                        "stopped",
                        "storage",
                        "disconnected",
                        "busy",
                        "expired",
                        "raw_unavailable",
                        "sdk",
                        "interrupted",
                    )
                    else "incomplete"
                )
                if self.reason not in ("market_end", "stopped", "duration"):
                    self.issue("abnormal_end")
        if seen["start"] != 1 or not hasattr(self, "day"):
            raise ValueError("錄製檔缺少起始資訊。")
        if seen["online"] != 1 or seen["subscribed"] != 1 or self.acks["raw"] != len(SYMBOLS):
            self.issue("ack")
        if (seen["capture_end"], seen["ended"]) not in ((0, 0), (1, 1)):
            self.issue("unclosed")
        if self.ended and not self.logout:
            self.issue("logout")
        # A normal unsubscribe emits SW001 *after* UNSUBSCRIBE_OK, when the
        # recorder is already winding down. Never ignore a mid-session SW001.
        final_disconnect = self.final_stats and self.final_stats.get("disconnected") is not False
        if self.channel_end or final_disconnect:
            codes = [code for code, _ in self.channel_end]
            ticks = [ns for _, ns in self.channel_end]
            expected = ["UNSUBSCRIBE_OK"] + (["DISCONNECTED"] if final_disconnect else [])
            if (
                not self.ended
                or not self.final_stats
                or not self.logout
                or self.reason not in ("stopped", "market_end", "duration")
                or codes != expected
                or not all(
                    type(ns) is int and 0 < ns <= self.final_stats["mono_ns"] for ns in ticks
                )
                or ticks != sorted(ticks)
            ):
                self.issue("raw_shutdown")
        if not self.last_stats:
            self.issue("no_stats")
        elif not self.ended:
            # The two async file writers can flush on different half-second boundaries.
            self.cut = self.last_stats["mono_ns"] - 2 * NANO
        if self.first_stats and self.last_stats:
            self.end = from_ns(self.last_stats["wall_ns"])
            self.start = from_ns(self.first_stats["wall_ns"])

    def _rows(self, source):
        def issue(code, index=0):
            if source == "QuoteTick":
                self.value_errors[code] += 1
            else:
                self.issue(code, index)

        expected = f"{STREAMS[source]}-{self.day}-g0001.jsonl"
        all_paths = list(self.folder.glob(f"{STREAMS[source]}-*.jsonl"))
        if not all_paths and source == "QuoteTick":
            if self.final_stats and self.final_stats["tick"].get("written"):
                self.value_errors["missing_file"] += 1
            return
        if len(all_paths) != 1 or all_paths[0].name != expected:
            issue("files_" + source)
            return
        f = self.input(self.folder / expected)
        previous = 0
        for row in f.read():
            index = f.count
            if (
                row.get("source") != source
                or row.get("generation") != 1
                or row.get("schema") != 1
                or row.get("mode") != "live"
                or row.get("odd_lot") is not False
                or type(row.get("capture_seq")) is not int
                or row["capture_seq"] != index
                or type(row.get("recv_mono_ns")) is not int
                or type(row.get("recv_wall_ns")) is not int
                or row["recv_mono_ns"] < previous
                or not isinstance(row.get("raw"), dict)
            ):
                issue("sequence_" + source, index)
                continue
            previous = row["recv_mono_ns"]
            raw = row["raw"]
            if raw.get("symbol") not in SYMBOLS or raw.get("exchange") != "TWSE":
                issue("scope", index)
                continue
            if self.cut and previous > self.cut:
                continue
            self.counts[source] += 1
            if source == "SWQuote":
                dtype = raw.get("data_type")
                if type(dtype) is not int or dtype not in (1, 2):
                    self.by_symbol[raw["symbol"]]["other"] += 1
                    continue
            yield row
        if self.final_stats:
            totals = self.final_stats[RAW[source]]
            if (
                f.count != totals.get("written", 0)
                or f.count != totals.get("offered", 0)
                or totals.get("queued") != 0
            ):
                if source == "QuoteTick":
                    self.value_errors["totals"] += 1
                else:
                    self.issue("totals_" + source)

    def _pair(self, inside, outside):
        src, q = inside["raw"], outside["raw"]
        symbol = q["symbol"]
        seq = outside["capture_seq"]
        stats = self.by_symbol[symbol]
        kind = q["data_type"]
        trial = q["simtrade"]
        wall = from_ns(outside["recv_wall_ns"])
        entered, decoded = src["entered_ns"], src["decoded_ns"]
        mono = outside["recv_mono_ns"]
        if (
            src["symbol"] != symbol
            or src["kind"] != (13 if kind == 1 else 2)
            or type(trial) is not int
            or trial not in (0, 1)
            or src["simtrade"] != trial
            or src["unsure"] is not False
            or type(entered) is not int
            or not (0 < entered <= decoded <= inside["recv_mono_ns"] <= mono)
            or not (0 <= src["pending"] < src["capacity"])
            or wall.date() != self.day
        ):
            self.issue("pair", seq)
            return
        self.max_pending = max(self.max_pending, src["pending"])
        lag = self.delays[symbol]
        lag["decode_ms"].append((decoded - entered) / 1e6)
        lag["delivery_ms"].append((mono - entered) / 1e6)
        stats["paired"] += 1
        self.first.setdefault(symbol, wall)
        self.last[symbol] = wall
        if trial:
            stats["trial"] += 1
            stamp = ""
        else:
            stamp = src["envelope"] if kind == 1 else src["match"]
            _validate_time(stamp)
            if q["datetime"] != stamp:
                self.issue("stamp", seq)
                return
            at = datetime.combine(self.day, canonical_time(stamp), TZ)
            label = "trade" if kind == 2 else "book"
            earlier = self.last.get((symbol, label))
            if earlier and at < earlier:
                stats["regressions"] += 1
            if earlier and kind == 2:
                lag["trade_gap_s"].append((at - earlier).total_seconds())
            self.last[symbol, label] = at
            delta = (wall - at).total_seconds()
            lag["wall_ms"].append(delta * 1000)
            if not -0.5 <= delta <= 3 or mono - entered > 3 * NANO:
                stats["outside"] += 1
            bin_at = at.replace(minute=at.minute // 5 * 5, second=0, microsecond=0)
            interval = self.intervals[bin_at.strftime("%H:%M")][symbol]
            if kind == 2:
                price = market_price(src["price"])
                if (
                    price != market_price(q["close"])
                    or src["qty"] != q["volume"]
                    or not src["qty"] > 0
                    or step(price, 0, self.day) != price
                ):
                    self.issue("price_qty", seq)
                    return
                stats["quantity"] += src["qty"]
                self.activity.add(symbol, at, wall)
                interval["quantity"] += src["qty"]
                interval["last"] = float(price)
                interval["low"] = min(interval.get("low", float(price)), float(price))
                interval["high"] = max(interval.get("high", float(price)), float(price))
                if src["match"] != src["envelope"]:
                    stats["separate_time"] += 1
            elif q["bid_volumes"][0] > 0 and q["ask_volumes"][0] > 0:
                bid, ask = market_price(q["bid_prices"][0]), market_price(q["ask_prices"][0])
                if bid < ask and step(bid, 1, self.day) == ask:
                    stats["tight"] += 1
                    interval["tight"] += 1
                interval["ask"] = float(ask)
                interval["bid"] = float(bid)
            stats[label] += 1
            interval[label] += 1
        if symbol == TARGET:
            keep = (
                "symbol",
                "exchange",
                "data_type",
                "simtrade",
                "datetime",
                "close",
                "volume",
                "bid_volumes",
                "ask_volumes",
                "bid_prices",
                "ask_prices",
            )
            quote = SimpleNamespace(**{k: q[k] for k in keep if k in q})
            self.target.append(MarketEvent(seq, wall, mono, entered, stamp, quote))

    def _data(self):
        for inside, outside in zip_longest(self._rows("Ingress"), self._rows("SWQuote")):
            if not inside or not outside:
                if not self.cut:
                    self.issue("unpaired")
                else:
                    self.counts["tail"] += 1
                continue
            try:
                self._pair(inside, outside)
            except (InvalidOperation, ValueError, TypeError, IndexError, KeyError, OverflowError):
                self.issue("format", outside["capture_seq"])
        for row in self._rows("QuoteTick"):
            q = row["raw"]
            if q.get("odd_lot") in (0, False) and q.get("simtrade") == 0:
                self.value[q["symbol"]] += 1
        for name, f in self.files.items():
            if f.invalid or (self.ended and f.partial):
                if name.startswith("value-ticks-"):
                    self.value_errors["damaged"] += 1
                else:
                    self.issue("damaged")
        for name in SYMBOLS:
            if not self.by_symbol[name]["book"] or not self.by_symbol[name]["trade"]:
                self.issue("empty_" + name)

    def summary(self):
        def span(d):
            return {s: clock_time(d[s]) for s in SYMBOLS if s in d}

        return dict(
            day=self.day.isoformat(),
            stamps=self.stamps,
            first=span(self.first),
            last=span(self.last),
            ended=self.ended,
            logout=self.logout,
            reason=self.reason,
            rawShutdown=[code for code, _ in self.channel_end],
            sources=self.meta,
            events=dict(self.counts),
            symbols=self.by_symbol,
            ack=self.acks,
            localTicks=self.local_ticks,
            valueRequested=self.value_requested,
            minutes=self.duration,
            peakQueue=self.max_pending,
            maxHeartbeatSeconds=round(self.heartbeat_gap, 3),
            latency={
                s: {k: distribution(vals) for k, vals in v.items()} for s, v in self.delays.items()
            },
            valueTicks=self.value,
            valueProblems=self.value_errors,
            issues=self.errors,
            firstIssueSeq=self.examples,
            files={name: f.summary() for name, f in self.files.items()},
            intervals=self.intervals,
            activity=(
                None
                if self.errors or any(x["regressions"] for x in self.by_symbol.values())
                else self.activity.summary()
            ),
        )
