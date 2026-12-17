"""Deterministic paper execution for the three workshop blueprints."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from .card_program import ProgramError, digest, table
from .offline_session import OfflineQuoteSession
from .selection_alert import select_pool
from .taiwan_market import BOARD_LOT
from .workshop_account import WorkshopAccount, ioc_observations
from .workshop_condition_paper import ConditionPaper
from .workshop_market import WorkshopMarket
from .workshop_ownership import PaperOwnership, select_positions
from .workshop_plan import BLUEPRINTS, blueprint_graph, compile_graph, pool_symbols
from .workshop_plan import compile_deck as compile_deck
from .workshop_plan import default_deck as default_deck
from .workshop_plan import number as number

SCHEMA = "steamer-workshop-replay/v1"
WAITING = {
    "liquidity": "等待 08:45 的盤前資料。",
    "watchlist": "等待 08:45 的盤前資料。",
    "shortPool": "等待當沖資格與盤前股池資料。",
    "touch": "等待候選股池與符合條件的正式成交。",
    "volume": "等待候選股池與符合條件的正式成交。",
    "inventory": "等待紙上帳戶的成交與庫存回報。",
    "intraday": "等待紙上帳戶的當日成交回報。",
    "exit": "等待已核對部位與停利／停損門檻。",
    "timed": "等待已核對部位與指定出場時間。",
    "imbalance": "等待股池、足夠的五檔覆蓋率與三次假強確認。",
    "short": "等待新成交與買一同時跌破支撐，並核對可用進場額度。",
    "ownership": "等待可對回策略原單的確認成交。",
    "cover": "等待策略部位與回補條件。",
    "journal": "等待上一階段完成，再寫入成果通知。",
}


@dataclass(frozen=True)
class Dataset:
    source: str
    title: str
    origin: str
    source_hash: str
    date: str
    universe: tuple[dict, ...]
    frames: tuple[dict, ...]
    counted: dict[str, int]
    description: str
    subscription_limit: int = 1000
    opening_cash: str = "10000000"

    def info(self) -> dict:
        return {
            "id": self.source, "title": self.title, "origin": self.origin, "sourceHash": self.source_hash,
            "date": self.date, "counts": self.counted, "description": self.description,
        }


@dataclass
class PaperPosition:
    symbol: str
    lots: int
    basis: Decimal
    round: str


@dataclass
class PaperEntry:
    symbol: str
    lots: int
    reserved: Decimal
    price: Decimal
    ownership: PaperOwnership
    observations: list[dict]


@dataclass
class Run:
    template: dict
    deck: dict
    plan_id: str
    market: WorkshopMarket
    quote_session: OfflineQuoteSession
    account: WorkshopAccount
    notify_on_pool: bool = False
    entry_paused: bool = False
    index: int = 0
    steps: list[dict | None] = field(default_factory=list)
    pool: list[str] = field(default_factory=list)
    pool_snapshot: dict | None = None
    market_resources: dict[str, str] = field(default_factory=dict)
    condition: ConditionPaper | None = None
    streak: Counter = field(default_factory=Counter)
    signal: tuple[str, Decimal, str] | None = None
    entry: PaperEntry | None = None
    positions: list[PaperPosition] = field(default_factory=list)
    receipts: list[dict] = field(default_factory=list)
    outcome: str = "waiting"

    def __post_init__(self):
        for index, (stage, slot) in enumerate(zip(self.deck["stages"], self.template["slots"], strict=True)):
            card = stage["card"]
            self.steps.append({"state": "waiting", "label": "等待事件" if index == 0 else "等待上游",
                               "detail": WAITING[card] if index == 0 else
                               WAITING[card] + f" 上游：{self.template['slots'][index-1]['label']}。"}
                              if card else None)

    def report(self, at: str) -> dict:
        quotes, books = self.market.quotes(at), self.market.books(at)
        states = self.market.coverage(at, self.market_resources)
        return {
            "template": self.template, "deck": self.deck, "index": self.index, "planId": self.plan_id,
            "steps": list(self.steps), "lastOutcome": self.outcome,
            "remainingLots": sum(item.lots for item in self.positions),
            "receipts": list(self.receipts), "marketResources": dict(self.market_resources),
            "market": {symbol: {**state, "price": (quotes.get(symbol) or {}).get("price"),
                                "bid": (books.get(symbol) or {}).get("bid")}
                       for symbol, state in states.items()},
            **({"positionOwnership": self.entry.ownership.snapshot()} if self.entry else {}),
            "ledger": self.condition.snapshot() if self.condition else self.account.snapshot(),
        }


def money(value: Decimal) -> str:
    return f"{value:,.0f}"


def deal(state: str, detail: str, label: str | None = None) -> tuple[str, str, str]:
    labels = {"waiting": "等待事件", "done": "已完成", "skipped": "未執行"}
    return state, label or labels[state], detail


def timestamp(day: str, clock: str) -> str:
    return day + "T" + (clock + ":00" if len(clock) == 5 else clock) + "+08:00"


def market_symbol(symbol: str) -> str:
    return "symbol-" + digest(symbol)[:24]


def market_subscribe(run: Run, symbols: list[str], date: str, at: str) -> list[str]:
    moment = timestamp(date, at)
    now = datetime.fromisoformat(moment)
    for symbol in dict.fromkeys(symbols):
        resource = run.quote_session.apply({"id": market_symbol(symbol), "kind": "session", "at": moment,
                                            "action": "subscribe", "symbol": market_symbol(symbol), "venue": "TWSE",
                                            "session": BOARD_LOT, "consumer": run.template["id"]}, now)
        run.market_resources[symbol] = resource["state"]
    return [symbol for symbol in symbols if run.market_resources[symbol] in ("subscribed", "shared")]


def pick_pool(run: Run, card: str, params: dict, dataset: Dataset, at: str):
    ranked = card != "watchlist"
    items = [row for row in dataset.universe if card != "shortPool" or row["eligible"]]
    selection_time = timestamp(dataset.date, at)
    expiry = timestamp(dataset.date, "13:30")
    rows = []
    for row in items:
        rows.append({"symbol": row["symbol"], "fields": {
            key: {"value": str(value), "observed_at": selection_time,
                  "available_at": selection_time, "expires_at": expiry}
            for key, value in (("price", row["reference"]), ("volume", row["volume"]))
        }})
    pool = select_pool({
        "version": "workshop-v1", "as_of": selection_time, "expires_at": expiry,
        "mode": "ranked" if ranked else "fixed", "symbols": [row["symbol"] for row in items],
        "observations": rows, "min_price": params.get("min", "0"),
        "max_price": params.get("max", "1000000000"), "top_n": int(number(params["count"])),
    })
    symbols = pool["symbols"][:int(number(params["count"]))]
    run.pool = market_subscribe(run, symbols, dataset.date, at)
    run.pool_snapshot = {**pool, "symbols": run.pool}
    detail = f"入選 {len(run.pool)} 檔：" + "、".join(run.pool) + "。" if run.pool else "入選 0 檔，略過下游進場。"
    limited = [symbol for symbol in symbols if run.market_resources[symbol] == "subscription_limit"]
    if limited:
        detail += " 行情配額已用完，以下標的待補：" + "、".join(limited) + "。"
    return deal("done", detail)


def assess_depth(run: Run, params: dict, frame: dict, dataset: Dataset):
    if not run.pool:
        return deal("skipped", "股池為空，無五檔可評分。")
    quotes = run.market.quotes(frame["at"])
    eligible = {
        symbol: book for symbol, book in run.market.books(frame["at"]).items()
        if symbol in run.pool and symbol in quotes and book["bid"] is not None and book["ask"] is not None
        and book.get("bids") and book.get("asks")
    }
    required = (len(run.pool) * int(number(params["coverage"])) + 99) // 100
    coverage = f"已評分 {len(eligible)}／{len(run.pool)} 檔（需 {required} 檔）。"
    if len(eligible) < required:
        run.streak.clear()
        states = run.market.coverage(frame["at"], run.pool)
        stale = sum("stale" in views.values() for views in states.values())
        return deal("waiting", coverage + (f" {stale} 檔行情已過期。" if stale else "") + " 等待有效成交與雙邊五檔。")
    refs = {row["symbol"]: number(row["reference"]) for row in dataset.universe}
    changed = frame.get("books", {})
    for symbol, book in eligible.items():
        if symbol not in changed:
            continue
        bid, ask = sum(book["bids"]), sum(book["asks"])
        imbalance = Decimal(100) * (ask - bid) / (ask + bid) if ask + bid else Decimal(0)
        if number(quotes[symbol]["price"]) <= refs[symbol] or imbalance < number(params["imbalance"]):
            run.streak[symbol] = 0
            continue
        run.streak[symbol] += 1
        if run.streak[symbol] >= 3:
            support = number(book.get("support", book["bid"]))
            run.signal = (symbol, support, frame["at"])
            return deal("done", f"{coverage} {symbol} 連續三次假強，支撐 {support}。")
    progress = max(run.streak.values(), default=0)
    return deal("waiting", f"{coverage} 已確認 {progress}／3 次，等待下一份有效的五檔。")


def exit_clock(params: dict) -> str:
    return f"13:{int(number(params.get('minute', '27'))):02}"


def exit_positions(run: Run, card: str, params: dict, frame: dict):
    if not run.positions:
        return deal("skipped", "沒有已核對可處置的部位。")
    if card == "cover" and frame["kind"] == "foreign":
        return deal("waiting", "收到同標的其他來源成交。本策略部位依原單歸屬，等待有效回補行情。", "部位歸屬已確認")
    cutoff = exit_clock(params)
    outputs = []
    remaining_quotes = {symbol: quote["lots"] for symbol, quote in frame.get("quotes", {}).items()}
    for index, position in enumerate(run.positions):
        if run.market_resources.get(position.symbol) not in ("shared", "subscribed"):
            continue
        quote = frame.get("quotes", {}).get(position.symbol)
        if not quote or remaining_quotes[position.symbol] < 1:
            continue
        trade = number(quote["price"])
        gross = position.basis - trade if card == "cover" else trade - position.basis
        per_share = gross - (position.basis + trade) * Decimal(".001")
        percent = per_share / position.basis * 100
        timed = frame["at"][:5] >= cutoff
        profit = card != "timed" and percent >= number(params["profit"])
        loss = card != "timed" and percent <= -number(params["stop"])
        if not (timed or profit or loss):
            continue
        try:
            order = run.account.submit("paper-" + digest([run.plan_id, position.symbol, frame["sequence"], index])[:24],
                                       symbol=position.symbol, strategy=run.plan_id,
                                       side="cover" if card == "cover" else "sell",
                                       lots=position.lots, price=trade, at=frame["at"])
        except ProgramError as error:
            if error.code in ("PAPER_CASH_UNAVAILABLE", "PAPER_POSITION_UNAVAILABLE"):
                outputs.append(f"{position.symbol} · {error.message}")
                continue
            raise
        for observation in ioc_observations(order, remaining_quotes[position.symbol]):
            run.account.observe(observation, at=frame["at"])
        lots = order.owner.snapshot()["filled_lots"]
        remaining_quotes[position.symbol] -= lots
        position.lots -= lots
        kind = "限時" if timed else "停利" if profit else "停損"
        action = "回補" if card == "cover" else "出場"
        outputs.append(f"{position.symbol} {position.round} · {kind} · {action} {lots} 張 @ {trade} · 模擬淨損益 {money(per_share * lots * 1000)} 元")
    run.positions = [position for position in run.positions if position.lots]
    detail = "；".join(outputs)
    if not run.positions:
        return deal("done", detail + "。剩餘 0 張。")
    wait = f"監看 {sum(position.lots for position in run.positions)} 張，等待 {cutoff}" + (" 限時出場。" if card == "timed" else " 或停利／停損。")
    return deal("waiting", detail + "。仍" + wait, "部分出場") if outputs else deal("waiting", wait)


def evaluate_stage(run: Run, stage: dict, frame: dict, dataset: Dataset):
    card, params = stage["card"], stage["values"]
    kind = frame["kind"]
    if card in ("liquidity", "watchlist", "shortPool") and kind == "pool":
        return pick_pool(run, card, params, dataset, frame["at"])
    if card in ("touch", "volume", "imbalance") and run.pool_snapshot is not None:
        stamp = timestamp(dataset.date, frame["at"])
        try:
            run.pool = pool_symbols(run.pool_snapshot, stamp, f"{run.plan_id}.{card}.pool")
        except ProgramError as error:
            if error.code == "FUTURE_SNAPSHOT":
                return deal("waiting", error.message)
            return deal("skipped", error.message, "股池無法使用")
    if run.entry_paused and card in ("touch", "volume", "short"):
        return deal("skipped", "本輪已暫停新進場，紙上部位守護仍執行。", "暫停新進場")
    if card in ("touch", "volume"):
        if not run.pool:
            return deal("skipped", "股池為空，未建立進場委託。")
        if run.condition is None:
            run.condition = ConditionPaper(run.plan_id, dataset.date, run.pool, card, params, cash=dataset.opening_cash)
        run.condition.feed(frame["at"], frame.get("quotes", {}))
        ledger = run.condition.snapshot()
        if ledger["outcome"] == "working":
            reserved = money(number(ledger["reserved_cash"]))
            waiting = "、".join(order["order_id"] for order in ledger["orders"] if order["remaining_shares"])
            return deal("waiting", f"原單 {waiting} · 已保留 {reserved} 元，等待後續撮合量。", "委託在途")
        if ledger["outcome"] == "insufficient":
            return deal("skipped", "風控拒絕紙上意圖，可用現金不足。", "資金不足")
        if ledger["outcome"] == "filled":
            detail = "；".join(f"{symbol} 達標 · 紙上買進 {shares // 1000} 張"
                              for symbol, shares in ledger["positions"].items())
            return deal("done", detail + " · 紙上帳本已入帳。")
        threshold = number(params["price"])
        return deal("waiting", f"等待股池標的觸及 {threshold} 元" +
                    (f"且成交達 {params['quantity']} 張。" if card == "volume" else "。"))
    if card in ("inventory", "intraday") and "positions" in frame:
        rows = select_positions(frame["positions"], intraday_only=card == "intraday")
        market_subscribe(run, [row["symbol"] for row in rows], dataset.date, frame["at"])
        run.positions = [PaperPosition(row["symbol"], row["lots"], number(row["basis"]), row["round"])
                         for row in rows]
        for position in run.positions:
            run.account.positions[position.symbol] = run.account.positions.get(position.symbol, 0) + position.lots
        listing = "、".join(f"{position.symbol} {position.lots} 張" for position in run.positions)
        return deal("done", f"核對完成：{listing}。") if listing else deal("skipped", "尚無符合納管範圍的部位。")
    if card in ("exit", "timed", "cover"):
        return exit_positions(run, card, params, frame)
    if card == "imbalance":
        return assess_depth(run, params, frame, dataset)
    if card == "short" and run.signal:
        symbol, support, _ = run.signal
        quote = frame.get("quotes", {}).get(symbol)
        book = run.market.books(frame["at"]).get(symbol)
        bid_value = (quote or {}).get("bid", (book or {}).get("bid"))
        if quote and book and bid_value is not None and number(quote["price"]) < support and number(bid_value) < support:
            bid = number(bid_value)
            lots = int(number(params["lots"]))
            reserved = bid * lots * 1000
            if reserved > number(params["budget"]):
                return deal("skipped", f"需預占 {money(reserved)} 元，本次額度不足。", "額度不足")
            available = quote["bidLots"] if "bidLots" in quote else book["bidLots"]
            if available < 1:
                return deal("waiting", "已跌破支撐，等待可用的買一撮合量。")
            filled = min(lots, available)
            reference = "paper-" + digest([run.plan_id, symbol, frame["sequence"]])[:24]
            order = run.account.submit(reference, symbol=symbol, strategy=run.plan_id, side="short",
                                       lots=lots, price=bid, at=frame["at"])
            # IOC outcomes come from the simulation's matched and unfilled book quantity.
            observations = ioc_observations(order, available)
            run.entry = PaperEntry(symbol, lots, reserved, bid, order.owner, observations)
            return deal("done", f"原單 {reference} · 預占 {money(reserved)} 元 · 紙上先賣 {lots} 張，撮合 {filled} 張，剩餘等待撤銷確認。")
    if card == "ownership" and run.entry:
        entry = run.entry
        for observation in [*entry.observations, *frame.get("paperReports", [])]:
            run.account.observe(observation, at=frame["at"])
        entry.observations.clear()
        status = entry.ownership.snapshot()
        reference = status["order_id"]
        if status["inflight"]:
            return deal("waiting", f"原單 {reference} 仍有 {status['remaining_lots']} 張待核對。")
        filled = status["filled_lots"]
        if not filled:
            return deal("skipped", f"{reference} 沒有確認成交，未建立策略部位。")
        run.positions = [PaperPosition(entry.symbol, filled, entry.price, "策略第 1 輪")]
        used = filled * entry.price * 1000
        return deal("done", f"{reference} 確認成交 {filled} 張 · 已用額度 {money(used)} 元 · 撤銷餘量已確認。外部成交保持獨立。")
    if card == "journal":
        return deal("done", f"已記錄上游結果及執行版本 {run.deck['version']}。")
    return deal("waiting", WAITING[card])


def advance(run: Run, frame: dict, dataset: Dataset):
    if run.index >= len(run.steps):
        return False
    stage = run.deck["stages"][run.index]
    last = run.steps[run.index]
    if frame["kind"] in ("close", "end") and stage["card"] != "journal":
        end_label = "錄檔結束" if frame["kind"] == "end" else "收盤"
        detail = end_label + (f"仍有 {sum(item.lots for item in run.positions)} 張未結部位。" if run.positions
                              else "前未收到符合條件的事件。")
        waiting = assess_depth(run, stage["values"], frame, dataset)[2] if stage["card"] == "imbalance" else last["detail"]
        detail += "最後等待：" + waiting
        if run.condition and run.condition.snapshot()["outcome"] == "working":
            state, label, detail = deal("waiting", end_label + "時仍有原單在途。保留額度，等待核對。", "委託在途")
        else:
            state, label, detail = deal("skipped", detail, "本次未觸發")
    else:
        state, label, detail = evaluate_stage(run, stage, frame, dataset)
    changed = (last["state"], last["label"], last["detail"]) != (state, label, detail)
    if changed or state != "waiting":
        run.steps[run.index] = {"state": state, "label": label, "detail": detail, "at": frame["at"]}
    if state != "waiting" or label != "等待事件" and changed:
        slot = run.template["slots"][run.index]
        run.receipts.append({"at": frame["at"], "title": f"{slot['label']} · {label}", "detail": detail})
    if state != "waiting":
        run.outcome = state
        if run.notify_on_pool and run.index == 0 and state == "done":
            detail = "股池已備妥，通知已記錄。條件單並行等待盤中行情。"
            run.steps[-1] = {"state": "done", "label": "已完成", "detail": detail, "at": frame["at"]}
            run.receipts.append({"at": frame["at"], "title": "成果通知 · 已完成", "detail": detail})
        following = next((i for i in range(run.index + 1, len(run.steps))
                          if run.steps[i] and run.steps[i]["state"] == "waiting"), len(run.steps))
        if state == "skipped":
            for i in range(run.index + 1, len(run.steps)):
                if run.steps[i] and run.steps[i]["state"] == "waiting":
                    run.steps[i] = {"state": "skipped", "label": "未執行", "detail": "上游未產生可用結果。", "at": frame["at"]}
            run.index = len(run.steps)
        else:
            run.index = following
            if following < len(run.steps):
                run.steps[following] = {"state": "waiting", "label": "等待事件", "detail": WAITING[run.deck["stages"][following]["card"]]}
    return changed


def scheduled_frames(dataset: Dataset, decks: dict):
    if dataset.origin != "synthetic":
        return dataset.frames
    planned = {exit_clock(stage["values"])
               for deck in decks.values() for stage in deck["stages"] if stage["card"] in ("timed", "exit", "cover")}
    occupied = {event["at"][:5] for event in dataset.frames}
    clocks = [{"at": at, "kind": "clock", "label": "排程時間已到，等待合適的成交行情"}
              for at in sorted(planned - occupied)]
    return sorted([*dataset.frames, *clocks], key=lambda event: event["at"])


def replay(dataset: Dataset, decks: dict, *, allowed: tuple[str, ...] = tuple(BLUEPRINTS),
           entry_paused: bool = False) -> dict:
    decks = table(decks, "decks", "", " ".join(allowed))
    if not decks:
        raise ProgramError("NO_DECK", "decks", "請先啟用這個資料來源可執行的藍圖。")
    market = WorkshopMarket()
    symbols = {row["symbol"] for row in dataset.universe}
    for event in dataset.frames:
        symbols.update(row["symbol"] for row in event.get("positions", []))
    quote_session = OfflineQuoteSession(
        {"account": "workshop-paper", "subscription_limit": dataset.subscription_limit},
        {market_symbol(symbol): {"venue": "TWSE"} for symbol in symbols},
    )
    origin = timestamp(dataset.date, "00:00")
    now = datetime.fromisoformat(origin)
    quote_session.apply({"id": "connect", "kind": "session", "at": origin, "action": "connect", "outcome": "ok"}, now)
    quote_session.apply({"id": "choose", "kind": "session", "at": origin, "action": "select_account",
                         "account": "workshop-paper"}, now)
    runs = []
    for key in allowed:
        if key not in decks:
            continue
        compiled = compile_graph(blueprint_graph(key, decks[key]))
        notify_on_pool = any(wire["from"] == {"card": "pool", "port": "receipt"} and
                             wire["to"] == {"card": "journal", "port": "upstream"}
                             for wire in compiled["plan"]["connections"])
        runs.append(Run(BLUEPRINTS[key], decks[key], compiled["plan_id"], market, quote_session,
                        WorkshopAccount(Decimal(dataset.opening_cash), {}), notify_on_pool, entry_paused))
    start = "08:40" if dataset.origin == "synthetic" else dataset.frames[0]["at"]
    reports = [{"at": start, "event": "本機引擎已載入資料", "runs": [run.report(start) for run in runs]}]
    frames_seen = 0
    for sequence, original in enumerate(scheduled_frames(dataset, decks), 1):
        scored = {symbol for run in runs for symbol in run.streak}
        prior_books = {symbol for symbol, state in market.coverage(original["at"], scored).items()
                       if state["book"] == "current"}
        update = market.feed(original)
        frame = {**original, "sequence": sequence, "quotes": update["quotes"], "books": update["books"]}
        for run in runs:
            stale_signal = bool(run.signal and (
                datetime.fromisoformat(timestamp(dataset.date, frame["at"])) -
                datetime.fromisoformat(timestamp(dataset.date, run.signal[2]))
            ).total_seconds() > market.max_age_seconds)
            if update["reset"] or stale_signal:
                run.streak.clear()
                run.signal = None
                if run.index < len(run.steps) and run.deck["stages"][run.index]["card"] == "short":
                    run.steps[run.index] = {"state": "waiting", "label": "等待上游", "detail": WAITING["short"]}
                    run.index -= 1
                    run.steps[run.index] = {"state": "waiting", "label": "等待有效五檔", "detail": WAITING["imbalance"]}
            else:
                for symbol in run.streak.keys() - prior_books:
                    del run.streak[symbol]
        previous = [(run.index, len(run.receipts)) for run in runs]
        changes = [advance(run, frame, dataset) for run in runs]
        frames_seen += 1
        transitioned = previous != [(run.index, len(run.receipts)) for run in runs]
        sampled_wait = any(changes) and frame["at"][:5] != reports[-1]["at"][:5]
        if transitioned or sampled_wait or dataset.origin == "synthetic" or frame["kind"] == "end":
            reports.append({"at": frame["at"], "event": frame["label"], "runs": [run.report(frame["at"]) for run in runs]})
        if all(run.index >= len(run.steps) for run in runs):
            break
    identity = digest({"schema": SCHEMA, "source": dataset.info(), "decks": decks, "reports": reports})
    return {
        "schema": SCHEMA, "status": "ok", "mode": "offline_paper", "brokerMutations": 0,
        "executionModel": "workshop-paper-2",
        "source": dataset.info(), "replayId": identity, "framesSeen": frames_seen, "frames": reports,
    }
