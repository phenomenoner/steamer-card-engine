"""Read-only recovery: prove an already identified original round is flat or keep it locked."""

from decimal import Decimal, InvalidOperation
import secrets
import time

from .live_evidence import Ticket
from .live_journal import order_key
from .acceptance_session import prompt
from .live_plan import Blocked, LOT, STATIONS, expense, money, step


def verify_broker_view(r, b, run):
    # The SDK's _update may finish on a timeout. A fresh independent broker
    # lookup by the account owner is required in addition to the repeated reads.
    challenge = str(secrets.randbelow(900000) + 100000)
    scope = secrets.token_hex(24)
    started = time.monotonic()
    r.stage("R3", "請另在券商端確認原委託終態、餘單及持股，再決定是否核銷。")
    answer = prompt(
        r,
        dict(
            stage="confirm",
            production=False,
            readback=True,
            challenge=challenge,
            scope=scope,
            title=STATIONS[b.plan.station] + " · 唯讀核銷",
            detail=f"{b.plan.day}　分公司 {b.branch}　帳號 {b.account}　股票 {b.plan.symbol}\n原批次 {run}\n只核對紀錄，不會送改撤。補檔可能不全，請另開券商查詢。",
            checks=[
                "已在券商端查回同一帳戶與原批次委託及成交，確認委託都已結束。",
                "同檔沒有餘單、待送委託或未決改撤，沒有其他人或策略操作本檔。",
                "本戶同檔持股為零，確認後允許程式再次查回並核銷原批次。",
            ],
        ),
    )
    if time.monotonic() - started >= 120 or answer != {"challenge": challenge, "scope": scope}:
        raise Blocked("未能確認券商端查核結果，繼續保留原批次。")
    r.guard()
    b.scope()
    b.zero_witness = True


def recover(r, b, db, run):
    r.stage("R3", "唯讀查核原批次的委託、成交及庫存，不會重送、改價或撤單。")
    entries = db.entries(run)
    try:
        buy = entries["buy"]
        b.low, b.high = (step(Decimal(buy[k]), 0, b.plan.day) for k in ("low", "high"))
        if not 0 < b.low < b.plan.limit < b.high:
            raise ValueError
    except (ValueError, InvalidOperation, KeyError, TypeError):
        raise Blocked("缺少原批次當日漲跌停證據，請保留額度並人工查明。") from None
    b.scope()
    position = b.inventory()
    trades = b.orders.get_trades(full=True)
    b.scope()
    r.check(
        "R3.inventory",
        "目前持股查核",
        not position,
        f"同一帳戶及標的查得 {position} 股。",
        "session",
    )
    if position:
        raise Blocked("仍有庫存，請立即至券商端人工確認餘單並處理。")
    tickets = []
    for leg, side in (("buy", "B"), ("sell", "S")):
        if leg not in entries or leg + ".not_called" in entries:
            continue
        ack = entries.get(leg + ".ack", entries.get(leg + ".seen", {}))
        matches = [
            (number, trade)
            for number, trade in trades.items()
            if order_key(b.identity, number) == ack.get("identity")
        ]
        if len(matches) != 1:
            raise Blocked("無法查回原單唯一識別。保留額度，請人工核對券商明細，勿重送。")
        number, trade = matches[0]
        ticket = Ticket(side, trade, Decimal(entries[leg]["price"]), number=number)
        if leg == "buy" and "change" in entries and "change.not_called" not in entries:
            ticket.changed = Decimal(entries["change"]["price"])
        ticket.cancelling = (
            "cancel_" + leg in entries and "cancel_" + leg + ".not_called" not in entries
        )
        tickets.append(ticket)
    if not tickets or b.clock.now().date() != b.plan.day:
        raise Blocked("無法用不同日期的當日報表核銷原單。請人工查核歷史委託、成交及交割。")
    for _ in range(2):
        r.guard()
        b.scope()
        if not b.read(tickets) or any(t.active for t in tickets):
            raise Blocked("原委託仍未終結或操作未查明，請至券商端人工確認。")
        b.scope()
        b.clock.sleep(1.1)
    b.check_working(witness=False, credit=False)
    # Reject discrepancies before asking for confirmation. Reconcile again
    # afterwards so a reply arriving during the prompt cannot unlock this run.
    reconcile(b, entries, tickets)
    if not b.zero_witness:
        verify_broker_view(r, b, run)
    if b.inventory() != 0:
        raise Blocked("仍有餘單或部位，不得解除保留。")
    b.scope()
    if not b.read(tickets) or any(t.active for t in tickets):
        raise Blocked("期末查回仍有未知結果。")
    b.scope()
    additions, cost, amount = reconcile(b, entries, tickets)
    r.guard()
    b.scope()
    if b.clock.now().date() != b.plan.day:
        raise Blocked("查核期間跨日，保留原批次，請人工核對。")
    b.check_working(credit=False)
    for key, body in additions:
        db.record(run, key, **body, recovered=True)
    b.check_working(credit=False)
    db.settle(run, cost=cost, turnover=amount, receipts=b.book.latest, recovery=True)
    r.check(
        "R3.recovered",
        "原批次已核銷",
        True,
        "原單終態與成交已核對，新增部位和餘單為零。不列入自動案例通過證據。",
        "session",
    )


def reconcile(b, entries, tickets):
    if (
        len(tickets) == 1
        and (tickets[0].fill or "D" not in tickets[0].acks)
        or len(tickets) == 2
        and not all(t.fill for t in tickets)
    ):
        raise Blocked("查回數量未歸零，請人工接手。")
    additions = []
    for leg, t in zip(("buy", "sell"), tickets, strict=False):
        t.require_terminal()
        identity = order_key(b.identity, t.number)
        for fn, action in (("I", leg), ("M", "change"), ("D", "cancel_" + leg)):
            if fn not in t.acks:
                continue
            remembered = entries.get(action + ".ack")
            seen = entries.get(leg + ".seen") if fn == "I" else None
            if seen and (
                seen.get("identity") != identity or seen.get("receipt") not in (None, t.proofs[fn])
            ):
                raise Blocked("原批次首次識別與查回操作不符。")
            prior = remembered or seen
            if (
                not prior
                or prior.get("identity") != identity
                or prior.get("receipt") != t.proofs[fn]
            ):
                raise Blocked("原操作識別、序號或內容未能核對，保留額度。")
            if not remembered:
                additions.append((action + ".ack", dict(identity=identity, receipt=t.proofs[fn])))
        if leg + ".fill" in entries:
            orig = entries[leg + ".fill"]
            if (
                not t.fill
                or orig.get("price") != money(t.fill)
                or orig.get("shares") != LOT
                or orig.get("receipt") != t.proofs["F"]
            ):
                raise Blocked("原成交識別、數量或價格與查回結果不符。")
        elif t.fill:
            additions.append(
                (leg + ".fill", dict(price=money(t.fill), shares=LOT, receipt=t.proofs["F"]))
            )
    cost = amount = 0
    if len(tickets) == 2:
        buy, sell = (t.fill for t in tickets)
        cost, amount = expense(buy, sell), int((buy + sell) * LOT)
    return additions, cost, amount
