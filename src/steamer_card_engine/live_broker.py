"""The isolated worker's SuperPy 2.1.4 boundary. The web service never owns an API."""

from decimal import Decimal
from threading import Event

from .acceptance_matching import _code, _number, identifier
from .acceptance_session import records, reference_price, scoped_rows
from .live_evidence import Book, Callbacks, Ticket
from .live_journal import account_key
from .live_plan import Blocked, LOT, digest, step
from .live_signals import Clock, Feed
from .live_starwave import watch_channel


def eligibility(table, symbol):
    if table is None:
        raise Blocked("未收到信用查詢的有效回覆，無法確認商品當沖資格。")
    try:
        rows = records(table)
    except ValueError:
        raise Blocked("信用查詢回覆的格式無法辨識，請至券商端查核。") from None
    if len(rows) != 1 or identifier(rows[0].get("StockNo")) != symbol:
        raise Blocked("查不到該檔唯一的信用資訊。")
    row = rows[0]
    # This supervised pilot only admits the TWSE / TWD / 10 combination from
    # the KGI TSECreditInfo equity example. Never infer it from the ticker.
    if (_code(row.get("Market")), _code(row.get("Currency")), _code(row.get("StockType"))) != (
        "H",
        "TWD",
        "10",
    ):
        raise Blocked("券商商品分類不在本版範圍（上市 H、台幣、證券分類 10）。")
    if (
        _code(row.get("ErrCode")) != "0"
        or _code(row.get("DTCode")) not in ("Y", "X")
        or _number(row.get("TradeUnit")) != LOT
    ):
        raise Blocked("無法確認可先買後賣現股當沖，或交易單位不是 1,000 股。")
    for k in ("BrokerWarn", "MarketControl", "DealStatus"):
        if k not in row or str(row[k]).strip() not in {"", "0", "N"}:
            raise Blocked("券商警示、市場控管或現股交易狀態未能確認為正常，請換檔或查核。")
    return _code(row["DTCode"])


class Broker:
    def __init__(self, sdk, api, plan, account, accounts, db, clock=Clock):
        self.sdk, self.api, self.plan = sdk, api, plan
        self.account, self.branch = account, accounts[account]
        self.clock = clock
        self.identity = account_key(plan.station, account, self.branch)
        self.book = Book(
            account,
            self.branch,
            accounts,
            plan,
            self.identity,
            db.retired(self.identity, plan.day, plan.symbol),
        )
        self.callbacks = Callbacks(clock)
        self.dead = Event()
        self.feed = None
        self.orders = api.Order
        self.owner = api.Order.create_order.__self__
        self.zero_witness = False
        self._inventory_reply = self._credit_reply = None
        self.user_session = api._logged_account
        self.api.set_disconnect_cb(lambda *_: self.dead.set())
        self.scope()
        self.orders.set_event(self.callbacks.receive)

    def scope(self):
        api = self.api
        # In 2.1.4 _update suppresses callbacks until its account backfill completes.
        if getattr(self.owner, "_show", None) is not True:
            raise Blocked("SDK 尚在補檔或交易回呼未啟用，不使用這個會話。")
        info = api.login_info().get("證券") or {}
        simulation = self.plan.station == "test"
        if (
            self.dead.is_set()
            or api.simulation is not simulation
            or api._logged_account != self.user_session
            or self.user_session[1] is not simulation
            or api.Order is not self.orders
            or info.get("account") != self.account
            or info.get("broker_id") != self.branch
            or self.owner._account != self.account
            or self.owner._broker_id != self.branch
            or any(
                fn.__self__ is not self.owner
                for fn in (
                    api.Order.create_order,
                    api.Order.update_order,
                    api.Order.cancel_order,
                    api.Order.get_trades,
                    api.Account.OrderReport,
                    api.Account.ExecReport,
                    api.Account.InventorySum,
                    api.Order.TSECreditInfo,
                )
            )
        ):
            raise Blocked("站別、帳戶、分公司或連線已改變，當次授權失效。")

    def _check_reply(self, attr, snapshot):
        if snapshot is None:
            return
        raw, stamp = snapshot
        if getattr(self.owner, attr, None) is not raw or digest(raw) != stamp:
            raise Blocked("SDK 查詢結果晚到或已異動，無法確認本次回覆的範圍。")

    def check_working(self, expected=None, *, witness=True, credit=True):
        # SuperPy 2.1.4 _show is set even on backfill timeout. Independently
        # require the operator's broker-side check, fresh inventory evidence
        # and the current same-symbol working set. Never block an owned cancel
        # on an unrelated credit response.
        self.scope()
        if witness and not self.zero_witness:
            raise Blocked("需由本人另在券商端核對本戶同檔餘單、庫存與未決操作。")
        if self._inventory_reply is None or credit and self._credit_reply is None:
            raise Blocked("缺少完整的庫存或信用查詢證據。")
        working = [
            (num, t)
            for num, t in self.orders.get_trades().items()
            if t.order.symbol == self.plan.symbol
        ]
        if expected is None:
            ok = not working
        else:
            ok = (
                len(working) == 1
                and working[0][0] == expected.number
                and working[0][1] is expected.trade
            )
        self.scope()
        self._check_reply("_p", self._inventory_reply)
        if credit:
            self._check_reply("_Credit", self._credit_reply)
        if not ok:
            raise Blocked("本戶同檔有未預期的在途委託，禁止新增操作或結案。")

    def inventory(self):
        self.scope()
        self._check_reply("_p", self._inventory_reply)
        frame = self.api.Account.InventorySum("B")
        if frame is None:
            raise Blocked("未收到有效的庫存回覆，無法確認持股或空倉，請至券商端查核。")
        try:
            table = records(frame)
        except ValueError:
            raise Blocked("庫存回覆的格式無法辨識，請至券商端查核。") from None
        self.scope()
        # InventorySum may project an empty first page even when later pages
        # carry holdings. Require all response pages and compare the complete
        # raw details to the view used for account and quantity checks.
        pages = getattr(self.owner, "_p", None)
        if (
            not isinstance(pages, list)
            or not pages
            or (self._inventory_reply and self._inventory_reply[0] is pages)
        ):
            raise Blocked("缺少本次庫存回覆，不能推定空倉。")
        stamp = digest(pages)
        raw = []
        for page in pages:
            if not isinstance(page, dict) or page.get("Code") != "MS0000":
                raise Blocked("庫存回覆含失敗或未知狀態，請在券商端確認。")
            try:
                raw.extend(records(page.get("Detail")))
            except ValueError:
                raise Blocked("部分庫存回覆缺少完整明細，不能推定空倉。") from None
        if len(raw) != len(table) or any(
            any(
                str(projected.get(k, "")).strip() != str(v).strip()
                for k, v in original.items()
                if k in {"Account", "BrokerID", "Symbol", "MKTYPE", "QUNIT", "DTCHECK0"}
                or "QTY" in k
            )
            for original, projected in zip(raw, table, strict=True)
        ):
            raise Blocked("SDK 庫存表和原始明細不一致，不能推定空倉。")
        self._inventory_reply = (pages, stamp)
        self._check_reply("_p", self._inventory_reply)
        rows, counts = scoped_rows(raw, "InventorySum", self.account, self.book.accounts)
        if (
            counts["unidentified"]
            or counts["conflict"]
            or any(not identifier(r.get("Symbol")) for r in rows)
        ):
            raise Blocked("庫存帳戶、分公司或商品欄位不完整。")
        hits = [r for r in rows if identifier(r["Symbol"]) == self.plan.symbol]
        if not hits:
            return 0
        if len(hits) != 1:
            raise Blocked("同檔庫存有多筆，無法確認唯一部位。")
        row = hits[0]
        if _code(row.get("MKTYPE")) != "1" or _number(row.get("QUNIT")) != LOT:
            raise Blocked("本戶庫存的市場或交易單位不符。")
        for kind in ("0", "3", "4", "9", "5"):
            for side in ("O",) if kind == "5" else ("I", "O"):
                ordered = _number(row.get(side + "_ORDQTY" + kind), whole=True)
                filled = _number(row.get(side + "_MATQTY" + kind), whole=True)
                if ordered is None or ordered != filled:
                    raise Blocked("庫存表顯示委託與成交數量未核平，請確認餘單及未決操作。")
        if any(_number(row.get("NETQTY" + kind), whole=True) != 0 for kind in ("3", "4", "9", "5")):
            raise Blocked("同檔有其他種類庫存或數量未知，不能接管。")
        qty = _number(row.get("NETQTY0"), whole=True)
        if qty not in (0, LOT):
            raise Blocked("同檔現股庫存數量異常，請人工確認。")
        if qty and _code(row.get("DTCHECK0")) not in ("X", "Y"):
            raise Blocked("庫存未確認可現股當沖，請立即人工接手。")
        if qty and (_number(row.get("SALEQTY0"), whole=True) or 0) < qty:
            raise Blocked("可賣股數不足，請立即人工確認當沖資格與庫存。")
        return int(qty)

    def validate_product(self):
        self.scope()
        self._check_reply("_Credit", self._credit_reply)
        code = eligibility(self.orders.TSECreditInfo(self.plan.symbol), self.plan.symbol)
        self.scope()
        raw = getattr(self.owner, "_Credit", None)
        if (
            not isinstance(raw, list)
            or not raw
            or (self._credit_reply and self._credit_reply[0] is raw)
        ):
            raise Blocked("缺少本次商品資格原始回覆。")
        stamp = digest(raw)
        if eligibility(raw, self.plan.symbol) != code:
            raise Blocked("信用查詢結果與原始回覆不同。")
        self._credit_reply = (raw, stamp)
        self._check_reply("_Credit", self._credit_reply)
        return code

    def market_channel(self):
        quote = self.api.SWQuote[0]
        watch_channel(quote, self.feed)
        return quote

    def prepare(self, r):
        self.scope()
        plan = self.plan
        items = []
        if not reference_price(self.orders, plan.symbol, r, self.clock.now, capture=items.append):
            raise Blocked("當日商品檔驗證未通過。")
        item = items[0]
        if str(item.market).lower() != "tse" or getattr(item, "day_trade", None) not in (
            "Yes",
            "OnlyBuy",
        ):
            raise Blocked("商品檔未確認為上市且允許現股先買後賣。")
        self.low, self.high = [
            step(Decimal(str(x)), 0, plan.day) for x in (item.bear_limit, item.bull_limit)
        ]
        self.check_prices(plan)
        self.dt = self.validate_product()
        self.flat([], preflight=True)
        self.feed = Feed(plan, self.low, self.high, self.clock)
        quote = self.market_channel()
        quote.set_event(self.feed.event)
        quote.set_cb(self.feed.receive)
        quote.subscribe(plan.symbol, odd=False)
        if "TWSE." + plan.symbol not in quote.get_subscriptions():
            raise Blocked("未取得上市整張行情訂閱確認。")
        self.feed.require_stream()
        self.scope()

    def check_prices(self, plan):
        profit, _, floor = plan.exits(plan.limit)
        if not self.low <= floor < plan.limit < profit <= self.high or (
            plan.trigger and plan.trigger <= self.low
        ):
            raise Blocked("進場、觸發或出場價超出今日漲跌停範圍。")

    def fix_entry_price(self, ask):
        plan = self.plan.at_ask(ask)
        self.check_prices(plan)
        self.plan = self.book.plan = self.feed.plan = plan
        return plan

    def read(self, tickets):
        self.scope()
        ready = self.book.read(self.api, tickets, self.callbacks)
        self.scope()
        if any(t.fill and not self.low <= t.fill <= self.high for t in tickets):
            raise Blocked("成交價格超出當日商品界限。")
        return ready

    def flat(self, tickets, *, preflight=False):
        if self.inventory() != 0:
            raise Blocked("本戶同檔庫存尚未歸零，不開新輪。")
        if not self.read(tickets) or any(t.active for t in tickets):
            raise Blocked("仍有未結委託或未決操作。")
        self.check_working(witness=not preflight, credit=not tickets)

    def mutable(self, ticket):
        if not ticket.active or self.orders.get_trades().get(ticket.number) is not ticket.trade:
            raise Blocked("無法確認委託仍有效，不改撤。")
        order, status = ticket.trade.order, ticket.trade.order_status
        if (
            _code(status.status) != "Submitted"
            or status.modified_quantity != 1
            or _number(status.modified_price) != (ticket.changed or ticket.price)
            or order.symbol != self.plan.symbol
            or _code(order.action) != ticket.side
            or (_code(order.odd_lot), _code(order.order_cond), _code(order.time_in_force))
            != ("0", "0", "0")
        ):
            raise Blocked("委託內容或餘量與原意圖不符，停止改撤。")

    def dispatch(self, action, ticket, price, guard):
        """Only the local state machine calls this after writing the immutable intent."""
        sdk, order = self.sdk, self.orders
        if self.plan.preset:
            raise Blocked("買進上限尚未換成已確認的單一限價，禁止交易。")
        self.scope()
        if action in ("buy", "sell"):
            buy = action == "buy"
            guard()
            trade = order.create_order(
                action=sdk.Action.Buy if buy else sdk.Action.Sell,
                symbol=self.plan.symbol,
                qty=1,
                price=float(price),
                time_in_force=sdk.TimeInForce.ROD,
                order_cond=sdk.OrderCond.CASH,
                odd_lot=sdk.OddLot.Common,
            )
            if trade is not None:
                return Ticket("B" if buy else "S", trade, price)
        elif action in ("change", "cancel_buy", "cancel_sell"):
            # Refresh receipts first. A fill while the intent was being committed
            # must be accounted for before testing whether the order is mutable.
            guard()
            if action == "change":
                ticket.changed = price
                result = order.update_order(ticket.number, price=float(price))
            else:
                ticket.cancelling = True
                result = order.cancel_order(ticket.number)
            if result is ticket.trade:
                return ticket
        raise Blocked("SDK 未提供同一筆操作的確認物件，禁止重送。")
