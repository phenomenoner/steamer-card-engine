"""One bounded buy → fill → local OCO → sell → reconcile. No retry of any effect."""

from datetime import timedelta

from .live_journal import order_key
from .live_plan import Blocked, LOT, expense, money, step
from .live_signals import decide

NAMES = {
    "buy": "買進",
    "change": "降一格改價",
    "cancel_buy": "撤買單餘量",
    "sell": "賣出",
    "cancel_sell": "撤賣單餘量",
}
WINNERS = {"stop": "停損", "profit": "停利", "timeout": "到期"}
FN = {"buy": "I", "change": "M", "cancel_buy": "D", "sell": "I", "cancel_sell": "D"}
INTERVAL = 1.15
ENTRY_SECONDS = 45
OPEN_SECONDS = 10
MAX_SECONDS = 240
BOOK_WAIT = 10


class Attempt:
    def __init__(
        self, broker, journal, run, version, stopped, notify, *, validate_new=None, check_grant=None
    ):
        self.broker, self.db, self.run, self.version = broker, journal, run, version
        self.plan = broker.plan
        self.clock = broker.clock
        self.stopped, self.notify = stopped, notify
        self.validate_new = validate_new
        self.check_grant = check_grant
        self.tickets = []
        self.sent = {}
        self.recorded = set()
        self.winner = None
        self.timed_book = None
        self.started = None
        self.buy_started = None
        self.last_call = float("-inf")
        self.closed = False
        self.cost = 0
        self.turnover = 0
        self.entry_seq = None
        self.stopped_once = False

    def stop(self):
        self.stopped_once = self.stopped_once or self.stopped()
        return self.stopped_once

    def status(self):
        bought, sold = (
            int(bool(len(self.tickets) > i and self.tickets[i].fill)) * LOT for i in range(2)
        )
        return dict(
            symbol=self.plan.symbol,
            case=self.plan.case,
            winner=self.winner,
            timedBook=self.timed_book is not None,
            bought=bought,
            sold=sold,
            remaining=bought - sold,
            safe=self.closed,
            active=sum(LOT for t in self.tickets if t.active),
            actions=list(self.sent),
            cost=self.cost,
            turnover=self.turnover,
            budget=self.plan.budget,
            totals=self.db.totals(self.plan.station, self.plan.day),
        )

    def tell(self, message, **data):
        self.notify(message, self.status(), data)

    def guard(self, action):
        now = self.clock.mono()
        if self.started is None or not 0 <= now - self.started < MAX_SECONDS:
            raise Blocked("本輪授權已到期，禁止再送單。")
        self.plan.check_clock(self.clock.now(), action in ("buy", "change"))
        if action == "buy" and now - self.started >= ENTRY_SECONDS:
            raise Blocked("進場有效時間已過。")
        if not action.startswith("cancel"):
            if self.stop():
                raise Blocked("已停止，禁止新單與改價。")
            self.broker.feed.require_stream()
        self.broker.scope()

    def entry_sample(self, after=None):
        sample = self.broker.feed.sample(after)
        if (
            not sample
            or sample.ask > step(sample.bid, 1, self.plan.day)
            or sample.last.price in (self.broker.low, self.broker.high)
        ):
            return None
        if self.plan.case == "A":
            return sample if self.plan.limit <= sample.bid else None
        if sample.ask <= self.plan.limit <= step(sample.ask, 1, self.plan.day):
            return sample
        return None

    def await_entry(self):
        plan = self.plan
        self.tell("已確認一次授權，等待進場條件，最多 45 秒。")
        # Arm only after confirmation and the last preflight. A queued print
        # can arrive after approval even though it traded before approval.
        # Neither side of a crossing may come from that backlog.
        armed_at = self.clock.now()
        armed_mono = self.clock.mono()
        previous = None
        self.entry_seq = self.broker.feed.sequence
        while self.clock.mono() - self.started < ENTRY_SECONDS:
            self.guard("buy")
            if plan.trigger:
                elapsed = timedelta(seconds=self.clock.mono() - armed_mono)
                if abs(self.clock.now() - armed_at - elapsed) > timedelta(milliseconds=500):
                    raise Blocked("系統時間已跳動，無法確認核准後的穿越。")
            sample = self.entry_sample(self.entry_seq)
            if sample:
                triggered = plan.trigger is None
                for tick in sample.ticks:
                    self.entry_seq = tick.sequence
                    if plan.trigger and (tick.at <= armed_at or tick.received <= armed_mono):
                        previous = None
                        continue
                    if (
                        plan.trigger
                        and previous is not None
                        and previous < plan.trigger <= tick.price
                    ):
                        triggered = True
                    previous = tick.price
                if triggered and (not plan.trigger or sample.last.price >= plan.trigger):
                    return True
            elif plan.trigger:
                # No crossing through stale or illiquid data.
                previous, self.entry_seq = None, self.broker.feed.sequence
            self.clock.sleep(0.1)
        self.closed = True
        self.tell("沒有符合的行情或穿越條件。本輪沒有委託，也不扣次數。")
        return False

    def read(self):
        ready = self.broker.read(self.tickets)
        for i, ticket in enumerate(self.tickets):
            leg = "sell" if i else "buy"
            identity = order_key(self.broker.identity, ticket.number)
            if ticket.number and leg + ".seen" not in self.recorded:
                self.db.record(
                    self.run, leg + ".seen", identity=identity, receipt=ticket.proofs.get("I")
                )
                self.recorded.add(leg + ".seen")
            for fn in ("I", "M", "D"):
                if fn not in ticket.acks:
                    continue
                action = {"I": leg, "M": "change", "D": "cancel_" + leg}[fn]
                if action not in self.recorded:
                    self.db.record(
                        self.run, action + ".ack", identity=identity, receipt=ticket.proofs[fn]
                    )
                    self.recorded.add(action)
                    self.tell(
                        NAMES[action] + "已受理並查回。",
                        action=action,
                        readback_ms=round((self.clock.mono() - self.sent[action]) * 1000, 2),
                    )
            key = leg + ".fill"
            if ticket.fill and "I" in ticket.acks and key not in self.recorded:
                self.db.record(
                    self.run, key, price=money(ticket.fill), shares=LOT, receipt=ticket.proofs["F"]
                )
                self.recorded.add(key)
                self.tell(
                    f"{NAMES[leg]}成交 1,000 股，成交價 {money(ticket.fill)} 元。",
                    leg=leg,
                    fill=money(ticket.fill),
                )
        return ready

    def spaced(self):
        remaining = self.last_call + INTERVAL - self.clock.mono()
        if remaining > 0:
            self.clock.sleep(remaining)

    def effect(self, action, ticket=None, price=None):
        self.spaced()
        if action in self.sent or action not in NAMES:
            raise Blocked("操作重複，禁止重送。")
        p, b = self.plan, self.broker
        # For the short supervised window, reserve the intent using the
        # confirmed preflight/fill. Do one complete live readback after the
        # durable write, including eligibility, before either new order.
        supervised = p.expiry == "book" and action in ("buy", "sell")
        if self.tickets and not supervised and not self.read():
            raise Blocked("仍有操作待確認。")
        if ticket and not ticket.active:
            return ticket  # A fill beat a proposed change or cancellation.
        self.guard(action)
        if action == "buy":
            if self.tickets or price != p.limit:
                raise Blocked("超出唯一進場限制。")
            if not supervised:
                b.flat([])
        elif action == "sell":
            buy = self.tickets[0]
            profit, _, floor = p.exits(buy.fill, b.low)
            if (
                len(self.tickets) != 1
                or buy.active
                or self.winner not in WINNERS
                or price != (profit if self.winner == "profit" else floor)
                or (not supervised and (b.inventory() != LOT or not self.read()))
            ):
                raise Blocked("無法確認本輪可賣的完整一張，不送出場單。")
            if supervised:
                buy.require_terminal()
        else:
            b.mutable(ticket)
            if action == "change" and (
                p.case != "A"
                or p.station != "test"
                or ticket.side != "B"
                or price != step(p.limit, -1, p.day)
            ):
                raise Blocked("超出改價授權。")

        def final_check():
            self.guard(action)
            if supervised and self.check_grant is not None:
                self.check_grant()
            if action in ("buy", "change"):
                sample = self.entry_sample()
                if not sample or (p.trigger and sample.last.price < p.trigger):
                    raise Blocked("送出前行情不再合格，已擋下操作。")
            if action == "sell":
                if self.timed_book is not None:
                    self.require_timed_bid(self.timed_book)
                elif not b.feed.sample():
                    raise Blocked("賣出前行情已過期，請立即在券商端確認持股並接手。")
                elif supervised and self.winner == "timeout":
                    self.require_exit_window(
                        self.tickets[0].reported_at + timedelta(seconds=p.hold)
                    )

        final_check()
        self.tell("即將" + NAMES[action] + "，先保存操作意圖。", action=action)
        body = dict(price=money(price) if price else None, shares=LOT)
        if action == "buy":
            body.update(low=money(b.low), high=money(b.high))
            self.db.begin(self.run, p, b.identity, self.version, b.high, body)
        else:
            self.db.intent(self.run, action, winner=self.winner, **body)

        def enter_sdk():
            # Re-read after durable I/O. A fill, new external order or account
            # change can arrive while writing the intent or progress display.
            if not action.startswith("cancel") and self.validate_new is not None:
                self.validate_new()
            if action in ("buy", "sell") and b.inventory() != (0 if action == "buy" else LOT):
                raise Blocked("送出前同檔庫存改變，已擋下操作。請核對券商端。")
            if supervised and b.validate_product() != b.dt:
                raise Blocked("送出前當沖資格已變更，請立即在券商端核對並接手。")
            if not self.read():
                raise Blocked("寫入意圖後無法再次確認原單，已攔下操作。")
            if action == "sell":
                self.tickets[0].require_terminal()
            if ticket is not None:
                b.mutable(ticket)
            if not action.startswith("cancel"):
                # The earlier grant can be revoked during a blocking SDK
                # query. Rebind it here, then verify the current local rows
                # and unmodified raw replies. Never gate an owned cancel.
                if supervised and self.validate_new is not None:
                    self.validate_new()
                b.check_working(ticket)
            final_check()
            if action == "buy":
                self.entry_seq = b.feed.sequence
                self.buy_started = self.clock.now()
            if not action.startswith("cancel"):
                if self.stop():
                    raise Blocked("呼叫前已收到停止訊號。")
                b.feed.require_stream()
            if action == "sell" and self.timed_book is not None:
                self.require_timed_bid(self.timed_book)
            self.sent[action] = self.clock.mono()

        try:
            result = b.dispatch(action, ticket, price, enter_sdk)
        except (Exception, SystemExit) as exc:
            if action not in self.sent:
                self.db.not_called(self.run, action)
                if action == "buy":
                    self.closed = True
                if ticket and ticket.fill and isinstance(exc, Blocked):
                    return ticket
                if not isinstance(exc, Blocked):
                    raise Blocked("呼叫 SDK 前的查核未完成，已記錄本動作未送出。") from None
            raise
        self.last_call = self.clock.mono()
        if ticket is None:
            self.tickets.append(result)
        self.tell(
            NAMES[action] + "已呼叫，等待券商受理及查回。",
            action=action,
            call_ms=round((self.last_call - self.sent[action]) * 1000, 2),
        )
        until = self.last_call + 10
        while self.clock.mono() < until:
            if self.read():
                return result
            self.clock.sleep(0.15)
        for _ in range(3):
            self.clock.sleep(1.1)
            if self.read():
                return result
        raise Blocked("逾時且三次補查仍無法確認結果，禁止重送。")

    def drain(self, ticket):
        deadline = self.clock.mono() + OPEN_SECONDS
        while ticket.active and self.clock.mono() < deadline:
            self.read()
            if self.stop() or self.broker.feed.failed.is_set() or not ticket.active:
                break
            self.clock.sleep(0.15)
        if ticket.active:
            self.effect("cancel_buy" if ticket.side == "B" else "cancel_sell", ticket)

    def require_exit_window(self, deadline, *, grace=0):
        """Neither new trades nor fresh quotes can extend an expired dispatch window."""
        elapsed = timedelta(seconds=self.clock.mono() - self.sent["buy"])
        now = self.clock.now()
        if (
            now < deadline + timedelta(seconds=grace)
            or now >= deadline + timedelta(seconds=BOOK_WAIT)
            or abs(now - self.buy_started - elapsed) > timedelta(milliseconds=500)
        ):
            raise Blocked("已超過到期出場時限或時鐘已變動，請立即在券商端接手。")

    def require_timed_bid(self, proof):
        """Recheck the same timer and approved floor, including after durable writes."""
        deadline, earliest, cursor, floor = proof
        self.require_exit_window(deadline, grace=3)
        if (
            self.plan.expiry != "book"
            or (self.timed_book is not None and self.winner != "timeout")
            or self.broker.feed.expiry_bid(deadline, earliest, cursor, floor) is None
        ):
            raise Blocked("到期後無法核對最新買一、成交順序或限價，請立即在券商端接手。")

    def timed_exit(self, deadline, cursor, floor):
        if self.plan.expiry != "book":
            return False
        earliest = self.sent["buy"] + (deadline - self.buy_started).total_seconds()
        proof = (deadline, earliest, cursor, floor)
        if self.broker.feed.expiry_bid(*proof) is None:
            return False
        self.require_timed_bid(proof)
        self.timed_book = proof
        self.winner = "timeout"
        self.tell("持有已到期，已核對到期後整張買一。依核准的出場限價賣出。")
        return True

    def protect(self, buy):
        target, stop, floor = self.plan.exits(buy.fill, self.broker.low)
        # Compare the broker's timestamp and buffered market timestamps in
        # Taipei time. Callback receipt and query completion can be much later.
        reported = buy.reported_at
        skew = timedelta(milliseconds=500)
        if not reported or not self.buy_started - skew <= reported <= self.clock.now() + skew:
            raise Blocked("成交回報時間與本輪委託不符，請立即人工接手。")
        deadline = reported + timedelta(seconds=self.plan.hold)
        self.tell(
            f"本機監看中，停利 {money(target)}、停損 {money(stop)}，"
            f"到期或停損以 {money(floor)} 元限價賣出。"
        )
        cursor = self.entry_seq
        waiting_for_book = False
        while True:
            self.guard("sell")
            sample = self.broker.feed.sample(cursor)
            now = self.clock.now()
            elapsed = timedelta(seconds=self.clock.mono() - self.sent["buy"])
            if abs(now - self.buy_started - elapsed) > skew:
                raise Blocked("系統時間已跳動，無法確認出場順序，請立即人工接手。")
            if self.plan.expiry == "book" and now >= deadline + timedelta(seconds=BOOK_WAIT):
                raise Blocked("到期後未能及時核對行情，請立即在券商端接手持股。")
            if sample:
                ticks = [
                    t for t in sample.ticks if t.at >= reported and t.received >= self.sent["buy"]
                ]
                cursor = sample.last.sequence
                self.winner = decide(self.plan, buy.fill, ticks, now, deadline)
                if not self.winner and now >= deadline and sample.last.at >= deadline:
                    self.winner = "timeout"
                if self.winner:
                    break
            if now >= deadline + timedelta(seconds=3):
                if self.plan.expiry != "book":
                    if not sample:
                        raise Blocked("到期時行情不完整，請立即人工接手持股。")
                    raise Blocked("到期後行情仍未追上回報時間，請立即人工接手持股。")
                if self.timed_exit(deadline, cursor, floor):
                    break
                if not waiting_for_book:
                    self.tell(f"持有已到期，等待有效買一或新成交，最多等到到期後 {BOOK_WAIT} 秒。")
                    waiting_for_book = True
            self.clock.sleep(0.08 if sample else 0.1)
        self.tell(WINNERS[self.winner] + "觸發，只保留一筆賣出意圖。")
        sell = self.effect("sell", price=target if self.winner == "profit" else floor)
        self.drain(sell)
        if not sell.fill:
            raise Blocked("出場未成交，仍持有 1,000 股。請立即至券商端接手。")

    def finish(self):
        for _ in range(3):
            self.clock.sleep(0.4)
            if self.read() and self.callbacks_complete():
                break
        self.broker.flat(self.tickets)
        self.read()
        for ticket in self.tickets:
            ticket.require_terminal()
        self.broker.check_working(credit=False)
        if self.tickets[0].fill:
            if len(self.tickets) != 2 or not self.tickets[1].fill:
                raise Blocked("仍有部位，請立即至券商端接手。")
            buy, sell = (t.fill for t in self.tickets)
            self.cost, self.turnover = expense(buy, sell), int((buy + sell) * LOT)
        self.db.settle(
            self.run, cost=self.cost, turnover=self.turnover, receipts=self.broker.book.latest
        )
        self.closed = True
        self.tell(f"本輪已核對餘單及新增部位皆為零，估計費損 {self.cost} 元。")

    def callbacks_complete(self):
        return bool(self.tickets) and all(
            t.required | ({"F"} if t.fill else set()) == set(t.callbacks) for t in self.tickets
        )

    def execute(self, *, approved_at=None):
        if self.started is not None:
            raise Blocked("當次授權已使用。")
        self.started = self.clock.mono() if approved_at is None else approved_at
        self.guard("buy")
        if not self.await_entry():
            return
        buy = self.effect("buy", price=self.plan.limit)
        if self.plan.case == "A" and buy.active and not self.stop():
            self.spaced()
            try:
                if not self.stop() and self.entry_sample():
                    self.effect("change", buy, step(self.plan.limit, -1, self.plan.day))
            except Blocked:
                # A veto before dispatch may leave a previously acknowledged buy
                # open. Keep its authorised cancellation path, never repeat a call.
                if "change" in self.sent:
                    raise
                self.tell("改價前狀態已改變，略過改價並核對原買單。")
                if buy.active:
                    self.effect("cancel_buy", buy)
        self.drain(buy)
        if buy.fill:
            if self.stop():
                raise Blocked("已停止，仍持有 1,000 股，請立即至券商端接手。")
            self.protect(buy)
        self.finish()
