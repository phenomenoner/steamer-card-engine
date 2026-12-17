"""Run the existing one-shot acceptance engine against paired, recorded market events.

Only the in-memory Scenario is used. A crossing on the book or a later trade
at a compatible price is an assumption, never a broker execution report.
"""

from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from functools import lru_cache
from pathlib import Path
import sqlite3
from statistics import median

from steamer_card_engine.live_engine import OPEN_SECONDS
from steamer_card_engine.live_journal import Journal
from steamer_card_engine.live_plan import (
    Blocked,
    Plan,
    START,
    LAST_ENTRY,
    TZ,
    day_preset,
    money,
    step,
)
from steamer_card_engine.live_rehearsal import Scenario
from steamer_card_engine.acceptance_session import canonical_time
from tools.market_tape import FileSlice, TARGET, NANO, clock_time, distribution, market_price

WINDOW_SECONDS = 180
CONFIRM_SECONDS = 5
MODELS = ("book", "print")


def _collect_peers(by_symbol, row, day):
    panel = {}
    for q in [row.get("quote"), *row.get("peers", [])]:
        if not isinstance(q, dict):
            continue
        try:
            code = q["c"]
            at = datetime.fromtimestamp(int(q["tlong"]) / 1000, TZ)
            if (
                not isinstance(code, str)
                or len(code) != 4
                or not code.isascii()
                or not code.isdigit()
                or q["d"] != day.strftime("%Y%m%d")
                or q["ex"] != "tse"
                or at.date() != day
                or q["t"] != at.strftime("%H:%M:%S")
                or not START <= at.time() < LAST_ENTRY
            ):
                continue
            name = q["n"]
            if not isinstance(name, str) or not 0 < len(name) <= 12 or not name.isalnum():
                continue
            volume = int(q["v"])
            if volume < 0:
                continue
            if code in panel or (at in by_symbol[code] and by_symbol[code][at][1] != volume):
                return {}
            panel[code] = (at, volume)
            by_symbol[code].setdefault(at, (name, volume, None, None))
            bid, ask = (market_price(q[k].split("_")[0]) for k in ("b", "a"))
            if (
                bid < ask
                and step(bid, 0, day) == bid
                and step(ask, 0, day) == ask
                and all(int(q[k].split("_")[0]) > 0 for k in ("g", "f"))
            ):
                by_symbol[code][at] = (name, volume, bid, ask)
        except (
            KeyError,
            TypeError,
            ValueError,
            OverflowError,
            ArithmeticError,
            OSError,
            AttributeError,
        ):
            continue
    return panel


def _joint_intervals(panels, symbols):
    """Adjacent 5-minute grid points, one whole response per point, no forward-filling."""
    chosen = {}
    for panel in panels:
        if TARGET not in panel or panel.keys() != symbols:
            continue
        center = panel[TARGET][0] + timedelta(seconds=150)
        center = center.replace(minute=center.minute // 5 * 5, second=0, microsecond=0)
        offsets = [(t - center).total_seconds() for t, _ in panel.values()]
        if min(offsets) < -150 or max(offsets) >= 150:
            continue
        key = max(map(abs, offsets)), sum(map(abs, offsets))
        if center not in chosen or key < chosen[center][0]:
            chosen[center] = key, panel
    for end in sorted(chosen):
        start = end - timedelta(minutes=5)
        if start not in chosen:
            continue
        a, b = chosen[start][1], chosen[end][1]
        if all(b[k][0] > a[k][0] and b[k][1] >= a[k][1] for k in symbols):
            yield start, end, a, b


def _peer_stats(by_symbol, day, pairs):
    config = day_preset(day)
    out = {}
    for code, seq in by_symbol.items():
        rows = sorted(seq.items())
        usable = [(b, a) for _, (_, _, b, a) in rows if b is not None and a is not None]
        changes = [
            (b[code][1] - a[code][1], (b[code][0] - a[code][0]).total_seconds())
            for _, _, a, b in pairs
        ]
        rates = [units * 60 / seconds for units, seconds in changes]
        tight = [a for b, a in usable if step(b, 1, day) == a]
        out[code] = dict(
            name=rows[-1][1][0],
            unique=len(rows),
            twoSided=len(usable),
            tight=len(tight),
            inRange=sum(D(9) <= a <= D(config["limit"]) for a in tight) if config else None,
            intervals=len(changes),
            growing=sum(units > 0 for units, _ in changes),
            delta=sum(units for units, _ in changes) if changes else None,
            medianPerMinute=round(median(rates), 2) if rates else None,
            lastVolume=rows[-1][1][1],
            firstAt=clock_time(rows[0][0]),
            lastAt=clock_time(rows[-1][0]),
        )
    return out


def reference(folder, day):
    """A slow public snapshot can corroborate fixed bounds only. Never feed it to a signal."""
    valid = []
    bounds = set()
    errors = 0
    sources = {}
    by_symbol = defaultdict(dict)
    panels = []
    for name in ("twse-6116.jsonl", "twse-refresh-6116.jsonl", "twse-market.jsonl"):
        path = Path(folder) / name
        if not path.is_file() or path.is_symlink():
            continue
        f = FileSlice(path)
        for row in f.read():
            try:
                q = row["quote"]
                received = datetime.fromisoformat(row["received"]).astimezone(TZ)
                stamped = datetime.fromtimestamp(int(q["tlong"]) / 1000, TZ)
                if (
                    q["c"] != TARGET
                    or q["d"] != day.strftime("%Y%m%d")
                    or q["ex"] != "tse"
                    or stamped.date() != day
                    or received.date() != day
                    or stamped.strftime("%H:%M:%S") != q["t"]
                ):
                    raise ValueError
                low, ref, high = (market_price(q[k]) for k in ("w", "y", "u"))
                if not low < ref < high or any(step(p, 0, day) != p for p in (low, ref, high)):
                    raise ValueError
                bounds.add((low, ref, high))
                valid.append((stamped, received))
                if name == "twse-market.jsonl" and isinstance(row.get("peers"), list):
                    panels.append(_collect_peers(by_symbol, row, day))
            except (KeyError, TypeError, ValueError, OverflowError, ArithmeticError, OSError):
                errors += 1
        sources[name] = f.summary()
        errors += f.invalid
    pairs = list(_joint_intervals(panels, by_symbol.keys()))
    config = day_preset(day)
    report = dict(
        sources=sources,
        requests=errors + len(valid),
        valid=len(valid),
        distinct=len({x[0] for x in valid}),
        lastReceived=clock_time(max(r for _, r in valid)) if valid else None,
        lastQuote=clock_time(max(t for t, _ in valid)) if valid else None,
        comparisonHours=[START.strftime("%H:%M"), LAST_ENTRY.strftime("%H:%M")],
        priceLimit=config["limit"] if config else None,
        lag_s=distribution([(r - t).total_seconds() for t, r in valid]),
        conflict=len(bounds) > 1,
        peers=_peer_stats(by_symbol, day, pairs),
        common=[(clock_time(start), clock_time(end)) for start, end, _, _ in pairs],
    )
    if len(bounds) == 1:
        low, ref, high = bounds.pop()
        report.update(low=money(low), reference=money(ref), high=money(high))
    return report


@lru_cache(maxsize=256)
def _barriers(plan, high):
    return plan.barriers(dict(attempts=0, turnover=0, cost=0), high)


def _variation(fixed, ticks, hold):
    """Parse public parameters; keep the dated timer policy only in this offline double."""
    data = fixed.data()
    data.pop("expiry", None)
    checked = Plan.parse(dict(data, profit=ticks, loss=ticks, hold=hold), fixed.day)
    return replace(checked, expiry=fixed.expiry)


class RecordedScenario(Scenario):
    """Drive the software double from the tape, without recreating any marketplace API."""

    def __init__(self, plan, model, records, start, origin):
        if model not in MODELS:
            raise ValueError("unknown fill assumption")
        super().__init__(plan, "cancel")  # acknowledges in memory, does not auto-fill
        self.model = model
        self.origin = origin
        self.start = start
        self.records = iter(records)
        self.next_row = next(self.records, None)
        self.anchor = start
        self.anchor_elapsed = 0.0
        self.pending = None
        self.receipts = []
        self.guarded = False
        self.last_seq = 0
        self.ready = False
        self.entry_at = None

    def now(self):
        return self.anchor + timedelta(seconds=self.elapsed - self.anchor_elapsed)

    def tick(self):
        # Scenario.attempt calls this once before the recorded clock is set up.
        if self.ready:
            self.sleep(0)

    def sleep(self, seconds):
        until = self.elapsed + seconds
        if until > WINDOW_SECONDS:
            raise Blocked("觀測片段已結束。")
        while self.next_row and self.next_row.mono <= self.origin + round(until * NANO):
            r = self.next_row
            self.next_row = next(self.records, None)
            self.elapsed = (r.mono - self.origin) / NANO
            if abs((self.now() - r.wall).total_seconds()) > 0.5:
                self.guarded = True
            self.anchor, self.anchor_elapsed = r.wall, self.elapsed
            self.last_seq = r.seq
            previous = self.feed.sequence
            self.feed.source.current = ((r.entered - self.origin) / NANO, r.stamp)
            try:
                self.feed.receive(r.quote)
            finally:
                self.feed.source.current = None
            if self.pending and not self.guarded and not self.feed.failed.is_set():
                self.maybe_fill(r, previous)
        self.elapsed = until

    def create_order(self, **kwargs):
        trade = super().create_order(**kwargs)
        self.pending = (trade, self.elapsed, self.now())
        if self.model == "book":
            self.maybe_fill()
        return trade

    def cancel_order(self, number):
        self.pending = None
        return super().cancel_order(number)

    def maybe_fill(self, row=None, previous=None):
        trade, sent, sent_wall = self.pending
        if self.elapsed - sent > OPEN_SECONDS or self.feed.failed.is_set():
            return
        buy = trade.order.action == "B"
        limit = D(str(trade.order.price))
        if row and row.entered <= self.origin + round(sent * NANO):
            return
        if self.model == "book":
            if row and row.quote.data_type != 1:
                return
            if not buy and self.trial.timed_book is not None:
                px = self.feed.expiry_bid(*self.trial.timed_book)
                if px is None:
                    return
            else:
                sample = self.feed.sample()
                if sample is None:
                    return
                px = sample.ask if buy else sample.bid
        else:
            if not row or row.quote.data_type != 2 or self.feed.sequence <= previous:
                return
            latest = self.feed.ticks[-1]
            if latest.at <= sent_wall or latest.received <= sent:
                return
            px = latest.price
        if (buy and px > limit) or (not buy and px < limit):
            return
        self.pending = None
        self._event(trade, "F", float(px))
        if buy:
            self.entry_at = self.now()
        self.receipts.append(
            dict(
                side=trade.order.action,
                at=clock_time(self.now()),
                limit=money(limit),
                price=money(px),
                seq=self.last_seq,
            )
        )

    def run_window(self, db, low, high, *, variation=None):
        trial = self.attempt(db)
        self.trial = trial
        broker = trial.broker
        broker.low = self.feed.low = low
        broker.high = self.feed.high = high
        self.feed.stream_check = lambda: self.ready and not self.guarded
        self.ready = True
        result = dict(start=clock_time(self.start), model=self.model)
        self.tick()
        try:
            if _barriers(self.plan, high):
                result["state"] = "budget"
                return result
            for count in range(151):
                sample = self.feed.sample()
                if sample and sample.ask <= step(sample.bid, 1, self.plan.day):
                    break
                if count == 150:
                    result["state"] = "no_quote"
                    return result
                self.sleep(0.2)
            result.update(
                ask=money(sample.ask),
                bid=money(sample.bid),
                fixedAt=clock_time(self.now()),
                fixedSeq=self.last_seq,
            )
            if not D(9) <= sample.ask <= self.plan.limit:
                result["state"] = "price"
                return result
            plan = broker.fix_entry_price(sample.ask)
            if variation is not None:
                # A separate, parsed, non-preset plan only inside this simulation.
                ticks, hold = variation
                plan = _variation(plan, ticks, hold)
                broker.check_prices(plan)
                broker.plan = broker.book.plan = self.feed.plan = plan
            self.plan = trial.plan = plan
            if _barriers(plan, high):
                result["state"] = "budget"
                return result
            # A fixed thinking delay is a scenario parameter, not a real approval.
            self.sleep(CONFIRM_SECONDS)
            trial.execute()
            if self.position or not trial.closed or db.outstanding():
                result["state"] = "residual"
            elif not self.calls:
                result["state"] = "no_entry"
            elif not self.receipts:
                result["state"] = "no_fill"
            elif len(self.receipts) == 2 and trial.callbacks_complete():
                result.update(state="flat", cost=trial.cost)
            else:
                result["state"] = "incomplete"
        except Blocked as exc:
            message = str(exc)
            result["state"] = "guard"
            if self.position:
                if trial.winner and "S" in [call for call, _ in self.calls]:
                    result["state"] = "no_sell" if "出場未成交" in message else "residual"
                elif "到期" in message and not trial.winner:
                    result["state"] = "timeout_gap"
                else:
                    result["state"] = "residual"
            result["detail"] = message
        finally:
            if self.entry_at is not None:
                result["expiry"] = clock_time(self.entry_at + timedelta(seconds=self.plan.hold))
                target, stop, floor = self.plan.exits(D(self.receipts[0]["price"]), low)
                result.update(target=money(target), stop=money(stop), floor=money(floor))
            result.update(
                winner=trial.winner,
                timedBook=trial.timed_book is not None,
                fills=self.receipts,
                actions=[c for c, _ in self.calls],
                held=self.position,
                elapsed=round(self.elapsed, 3),
                endSeq=self.last_seq,
            )
        return result


def explain_wait(row, records, day):
    """Join following observed prints only after the engine has returned."""
    if row["state"] != "timeout_gap":
        return
    expiry = datetime.combine(day, canonical_time(row["expiry"]), TZ)
    previous = None
    for r in records:
        if r.quote.simtrade or r.quote.data_type != 2:
            continue
        at = datetime.combine(day, canonical_time(r.stamp), TZ)
        if at < expiry:
            previous = r.stamp
            continue
        row.update(
            priorTrade=previous,
            nextTrade=r.stamp,
            nextDelivery=clock_time(r.wall),
            waitSeconds=round((r.wall - expiry).total_seconds(), 3),
        )
        return
    row["priorTrade"] = previous


def replay(tape, reference_data):
    """One fresh SQLite :memory: journal per model and independent observation window."""
    config = day_preset(tape.day)
    if tape.errors:
        return dict(skip="quality")
    if not config or config.get("symbol") != TARGET or config.get("case") != "B":
        return dict(skip="date")
    if not reference_data.get("low") or reference_data.get("conflict"):
        return dict(skip="bounds")
    plan = Plan.parse(config, tape.day)
    low, high = D(reference_data["low"]), D(reference_data["high"])
    signals = tape.target
    first_stats = tape.first_stats
    session = tape.start
    anchor = first_stats["mono_ns"]
    stop = tape.cut or tape.last_stats["mono_ns"]
    when = max(
        datetime.combine(tape.day, START, TZ),
        session.replace(second=0, microsecond=0) + timedelta(minutes=1),
    )
    limit = datetime.combine(tape.day, LAST_ENTRY, TZ)
    times = [s.mono for s in signals]
    if any(b < a for a, b in zip(times, times[1:])):
        return dict(skip="quality")
    base = (plan.profit, plan.hold)
    cases = {param: [] for param in (base, (3, 30), (2, 60), (3, 60))}
    while when < limit:
        origin = anchor + round((when - session).total_seconds() * NANO)
        end = origin + WINDOW_SECONDS * NANO
        if end > stop:
            break
        window = signals[bisect_left(times, origin) : bisect_left(times, end)]
        for param, rows in cases.items():
            for model in MODELS:
                with closing(sqlite3.connect(":memory:")) as db:
                    s = RecordedScenario(plan, model, window, when, origin)
                    result = s.run_window(
                        Journal(db), low, high, variation=None if param == base else param
                    )
                    explain_wait(result, window, tape.day)
                    rows.append(result)
        when += timedelta(seconds=WINDOW_SECONDS)
    rows = cases[base]
    variants = []
    for (ticks, hold), results in cases.items():
        p = _variation(plan.at_ask(plan.limit), ticks, hold)
        variants.append(
            dict(
                ticks=ticks,
                hold=hold,
                reserve=p.estimate(high)["reserve"],
                models=summary_by_model(results),
                outcomes=[
                    {k: r[k] for k in ("start", "model", "state", "winner", "held", "endSeq")}
                    for r in results
                ],
            )
        )
    return dict(
        models=summary_by_model(rows),
        windows=rows,
        variations=variants,
        window_seconds=WINDOW_SECONDS,
        confirm_seconds=CONFIRM_SECONDS,
        plan=plan.data(),
        estimate=plan.estimate(high),
    )


def summary_by_model(rows):
    models = {}
    for model in MODELS:
        group = [r for r in rows if r["model"] == model]
        models[model] = dict(
            windows=len(group),
            states=Counter(r["state"] for r in group),
            triggers=Counter(r["winner"] for r in group if r.get("winner")),
            buys=sum(bool(r["fills"]) for r in group),
            held=sum(r["held"] > 0 for r in group),
            costs=distribution([r["cost"] for r in group if "cost" in r]),
        )
    return models
