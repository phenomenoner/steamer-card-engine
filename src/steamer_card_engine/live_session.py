"""Native authentication and approval for one supervised acceptance run."""

import secrets
import time

from .acceptance_report import read
from .acceptance_session import available_accounts, prompt
from .live_admission import current_version, desktop_enabled, production_admitted, restrictions
from .live_broker import Broker
from .live_engine import Attempt, BOOK_WAIT, NAMES, WINNERS
from .live_journal import ledger
from .live_plan import Blocked, CASES, Plan, STATIONS, digest, money, step, taipei
from .live_rehearsal import rehearse


def preflight_guard(r, plan, version, *, recovery=False):
    """A form may outlive its desktop, the permitted build or the entry window."""
    if not desktop_enabled() or current_version() != version:
        raise Blocked("桌面服務或程式版本有異動，請重新開啟。")
    if not recovery:
        if plan.station == "production" and not production_admitted(version, plan):
            raise Blocked("本輪開放範圍有異動，請重新預檢。")
        plan.check_clock(taipei())
    r.guard()


def login(r, sdk, plan, recovery, version):
    title = STATIONS[plan.station] + (" · 唯讀復原" if recovery else " · 交易前檢查")
    r.stage("R3", title + "，請在本機視窗登入。")
    preflight_guard(r, plan, version, recovery=recovery)
    user, pwd = prompt(
        r,
        dict(
            stage="login",
            title=title,
            station=STATIONS[plan.station],
            symbol=plan.symbol,
            detail="只取得帳戶清單。登入和選帳均不會送出委託。",
        ),
    )
    try:
        r.stage("R3", "登入 SDK，正在取得本次可用證券帳戶。")
        preflight_guard(r, plan, version, recovery=recovery)
        api = sdk.login(person_id=user, person_pwd=pwd, simulation=plan.station == "test")
    finally:
        del user, pwd
    if not callable(getattr(api, "show_account", None)):
        raise Blocked("SDK 登入未成功，請核對站別、憑證與帳戶。")
    return api


def select(r, sdk, api, plan, db, recovery, version):
    accounts = available_accounts(api)
    if not accounts:
        raise Blocked("查無可唯一識別的證券帳戶。")
    r.check("C01.login", "SDK 登入成功", True, "已從 SDK 取得證券帳戶清單。", "session")
    r.stage("R3", "請從本次 SDK 清單選擇帳戶。")
    labels = [
        f"{i}. 分公司 {branch}　證券帳號 {key}"
        for i, (key, branch) in enumerate(accounts.items(), 1)
    ]
    index = prompt(
        r,
        dict(
            stage="account",
            title=STATIONS[plan.station],
            labels=labels,
            detail="唯讀查回原批次，不重送。"
            if recovery
            else "先預檢，通過並另外確認才有交易權限。",
        ),
    )
    if type(index) is not int or not 0 <= index < len(labels):
        raise Blocked("帳戶選擇無效。")
    account = list(accounts)[index]
    r.stage("R3", "正在核對 SDK 帳戶、分公司及站別。")
    preflight_guard(r, plan, version, recovery=recovery)
    api.set_Account(account)
    b = Broker(sdk, api, plan, account, accounts, db)
    r.check("C01.session", "登入與選帳回讀", True, "已核對站別、證券帳戶與分公司。", "session")
    return b


def confirm(r, b, totals, version, sample):
    p = b.plan
    e = p.estimate(b.high)
    single = p.expiry == "book"
    if single and (p.preset or not p.profile_stamp() or p.station != "production"):
        raise Blocked("這一輪未完成當日設定與實際限價的核對。")
    challenge = secrets.token_hex(24) if single else str(secrets.randbelow(900000) + 100000)
    production = p.station == "production"
    trigger = f"先由下往上穿越 {money(p.trigger)} 元，" if p.trigger else ""
    change = f"可降至 {e['change']} 元改價一次，" if e["change"] else "不改價，"
    wait = BOOK_WAIT if single else 3
    detail = (
        f"{p.day}　分公司 {b.branch}　證券帳號 {b.account}　案例 {p.case} {CASES[p.case]}\n"
        f"上市 {p.symbol}　現股先買後賣　整張 1,000 股　限價 ROD　只跑一輪\n"
        f"買一 {money(sample.bid)}　賣一 {money(sample.ask)}　成交 {money(sample.last.price)}　"
        f"跌停 {money(b.low)}　漲停 {money(b.high)}　當沖碼 {b.dt}\n"
        f"SDK 查無同檔庫存及餘單，補檔可能不全。{trigger}45 秒內限價 {money(p.limit)} 元買 1 張。{change}未成撤餘。\n"
        f"依實際買進成交價，往上 {p.profit} 格停利、往下 {p.loss} 格停損，或 {p.hold} 秒到期。\n"
        f"以券商成交回報時間起算，到期最多補等行情 {wait} 秒。回報晚到可能延誤出場。\n"
        f"按買價上限試算，停利 {e['target']} 元、停損 {e['stop']} 元。只賣 1 張一次。\n"
        f"停利用目標價，停損與到期用停損再低一格（示例 {e['floor']} 元，最低為跌停）。\n"
        "買賣各等 10 秒未成可各撤餘一次。停止或關窗禁止新單及改價，僅處理已核准撤餘。\n"
        "台北 09:01 起，13:18 前進場，13:24 前收尾。授權最多 240 秒，未成交不追單。\n"
        f"本輪需資金 {e['principal']}／上限 {p.cash} 元，成交金額預留 {e['notional']} 元。\n"
        f"當日已用次數 {totals['attempts']}／{p.attempts}，成交額 {totals['turnover']}／{p.turnover} 元，"
        f"費損 {totals['cost']}／{p.budget} 元，本輪另留 {e['reserve']} 元。\n"
        "限價不保證成交。斷線或停機可能失去保護，留下整張持股，損失可能超過預算。"
    )
    checks = [
        "已另在券商查詢本戶同檔無持股、餘單、待送及未決改撤，這一輪由 Steamer 單獨操作。",
        "已確認一般股票、先買後賣資格、可用額度、現金和整張交割能力，會在場接手。",
        "同意上列進場、改撤範圍、互斥及到期出場。"
        + ("這是正式實單。" if production else "僅限測試站。"),
    ]
    if single:
        detail += (
            "\n到期補等 3 秒仍無新成交時，只在收到到期後的有效整張買一且不低於出場限價時，"
            "以原限價送一次。無法核對或賣不掉時請立即接手。"
        )
    mode = "hold" if single else "code"
    scope = digest(
        [r.folder.name, p.stamp, b.identity, version, totals, challenge, mode, detail, checks]
    )
    started = time.monotonic()
    answer = prompt(
        r,
        dict(
            stage="confirm",
            title=STATIONS[p.station] + " · 核准這一輪",
            production=production,
            detail=detail,
            checks=checks,
            challenge=challenge,
            scope=scope,
            hold_symbol=p.symbol if single else None,
        ),
    )
    expected = {"challenge": challenge, "scope": scope}
    if single:
        expected["gesture"] = "hold"
    elapsed = time.monotonic() - started
    if answer != expected or elapsed >= 120 or (single and elapsed < 1):
        raise Blocked("確認內容不符或已過期，本次沒有操作權。")
    r.guard()
    b.scope()
    b.zero_witness = True


def evidence(r, attempt):
    tickets = attempt.tickets
    source = attempt.plan.station
    if not tickets:
        r.check("R3.entry", "進場條件", None, "條件未成立，未送單。", source)
        return False
    filled = sum(bool(t.fill) for t in tickets)
    permit = attempt.plan.case == "A"
    for i, ticket in enumerate(tickets):
        leg = "sell" if i else "buy"
        for action, fn in ((leg, "I"), ("change", "M"), ("cancel_" + leg, "D")):
            if action not in attempt.sent or (i and action == "change"):
                continue
            at = ticket.callbacks.get(fn)
            latency = (
                "" if at is None else f" 回呼耗時 {(at - attempt.sent[action]) * 1000:.1f} ms。"
            )
            r.check(
                "C06." + action,
                NAMES[action],
                fn in ticket.acks,
                "已核對本輪意圖、操作序號及查詢結果。" + latency,
                source,
            )
    callbacks = attempt.callbacks_complete()
    r.check("C07.orders", "委託查詢", True, f"本輪核對 {len(tickets)} 筆自有委託。", source)
    r.check(
        "C07.events",
        "交易回呼",
        True if callbacks else None,
        "各操作與成交回呼均唯一對應。" if callbacks else "回呼不足，查詢不替代回呼證據。",
        source,
    )
    if filled or not permit:
        r.check(
            "C07.fills",
            "成交查詢",
            True if filled else None,
            f"本輪有 {filled} 筆已確認成交。",
            source,
        )
        r.check(
            "D02.scope",
            "查詢關聯",
            True if filled == 2 else None,
            f"已唯一關聯 {filled} 筆，僅計本輪的進出場。",
            source,
        )
    if permit:
        complete = {"buy", "change", "cancel_buy"} <= attempt.recorded
        r.check(
            "R3.T1",
            "新單、改價與撤餘",
            True if complete else None,
            "已核對三項操作。" if complete else "無可改撤餘量或已停用，不另下單補測。",
            source,
        )
    else:
        complete = filled == 2
        r.check(
            "R3.T2",
            "進出場生命週期",
            True if complete else None,
            (
                "到期後核對買一出場"
                if attempt.timed_book
                else WINNERS.get(attempt.winner, "沒有進場成交")
            )
            + "。僅計本次發生的分支。",
            source,
        )
    r.check(
        "R3.flat",
        "安全收尾",
        attempt.closed,
        f"本輪未結委託及新增部位為零。估計耗用 {attempt.cost} 元，仍須核對券商帳單。",
        source,
    )
    return complete and callbacks and attempt.closed and not attempt.stop()


def operate(r, broker, db, version):
    plan = broker.plan
    run = r.folder.name
    r.stage("R3", "核對當日商品檔、現股當沖碼、同檔庫存及未結委託。")
    broker.prepare(r)
    totals = db.totals(plan.station, plan.day)
    reasons = plan.barriers(totals, broker.high)
    if reasons:
        raise Blocked("".join(reasons))
    wait = 65 if plan.expiry == "book" else 30
    r.stage("R3", f"等待同一檔上市整張即時五檔及成交，最多 {wait} 秒。期間不會送單。")
    end = time.monotonic() + wait
    while True:
        r.guard()
        plan.check_clock(taipei())
        broker.scope()
        sample = broker.feed.sample()
        if sample and sample.ask <= step(sample.bid, 1, plan.day):
            break
        if time.monotonic() >= end:
            raise Blocked("未取得三秒內成交及雙邊一格價差，沒有下單。")
        time.sleep(0.2)
    if plan.preset:
        cap = plan.limit
        plan = broker.fix_entry_price(sample.ask)
        reasons = plan.barriers(totals, broker.high)
        if reasons:
            raise Blocked("".join(reasons))
        r.reconcile["rehearsal"] = rehearse(plan)
        r.event("fixed_limit", ceiling=money(cap), ask=money(sample.ask), limit=money(plan.limit))
        r.guard()
        broker.scope()
        fresh = broker.feed.sample()
        if not fresh or fresh.ask != plan.limit or fresh.ask > step(fresh.bid, 1, plan.day):
            raise Blocked("試算期間賣一或價差變動，請重新預檢。未送單。")
        sample = fresh
    r.check(
        "R3.preflight",
        "本輪商品與資源查核",
        True,
        f"{plan.symbol} 允許先買後賣，交易單位 1,000 股。SDK 查無同檔在途與持股，仍需本人在券商端查證。",
        "session",
    )
    r.stage("R3", "請在本機視窗核對並決定是否授權本輪，取消不會送單。")
    preflight_guard(r, plan, version)
    confirm(r, broker, totals, version, sample)
    approved_at = broker.clock.mono()
    if (
        current_version() != version
        or broker.validate_product() != broker.dt
        or totals != db.totals(plan.station, plan.day)
    ):
        raise Blocked("確認後程式、商品資格或額度有異動，請重新預檢。")
    blocked = restrictions(plan, db, r.folder.parent, version, taipei())
    if blocked:
        raise Blocked("".join(blocked))
    r.guard()
    r.manifest["trade_enabled"] = True
    r.manifest["limits"] = plan.data()
    r.stage("R3", "已由本人確認，這次授權只限本輪。")

    def notify(message, state, detail):
        r.reconcile["trade"] = state
        r.event("trade", state=state, **detail)
        r.stage("R3", message)

    def check_grant():
        if plan.station == "production" and not production_admitted(version, plan):
            raise Blocked("核准後本輪開放範圍有異動，請在券商端核對並接手。")

    def validate_new():
        if not desktop_enabled() or current_version() != version:
            raise Blocked("核准後程式版本有異動，不再送新單或改價。")
        check_grant()

    attempt = Attempt(
        broker,
        db,
        run,
        version,
        r.stopping,
        notify,
        validate_new=validate_new,
        check_grant=check_grant,
    )
    try:
        attempt.execute(approved_at=approved_at)
        return evidence(r, attempt)
    finally:
        r.reconcile["trade"] = attempt.status()
        if db.outstanding():
            r.check(
                "R3.open",
                "需要人工接手",
                False,
                "可能仍有委託或持股。請立即在券商端確認餘單、成交及庫存。本機已禁止新批次，不會自動重送。",
                plan.station,
            )


def session(r, sdk):
    from .live_recovery import recover

    recovery = r.manifest["mode"] == "recover"
    request = read(r.folder, "request.json")
    if not desktop_enabled() or current_version() != request["version"]:
        raise Blocked("桌面服務或程式版本有異動，請重新開啟。")
    version = request["version"]
    with ledger(exclusive=True) as db:
        if recovery:
            prior = db.outstanding()
            if not prior or prior[0] != request["prior"]:
                raise Blocked("原批次狀態已變更，請更新狀態。")
            _, account_hash, plan = prior
        else:
            plan = Plan.parse(request["plan"], taipei().date())
            if plan.stamp != request["stamp"]:
                raise Blocked("跨日或設定已改變，請重新演練。")
            blocked = restrictions(plan, db, r.folder.parent, version, taipei())
            if blocked:
                raise Blocked("".join(blocked))
            trials = rehearse(plan)
            r.reconcile["rehearsal"] = trials
            r.check("R3.simulation", "同設定離線演練", True, f"{len(trials)} 條合成路徑符合預期。")
        r.manifest.update(version=version, environment=plan.station)
        api = login(r, sdk, plan, recovery, version)
        broker = None
        try:
            broker = select(r, sdk, api, plan, db, recovery, version)
            if recovery:
                if broker.identity != account_hash:
                    raise Blocked("與原批次帳戶不一致，請選擇相同的證券帳戶。")
                recover(r, broker, db, prior[0])
            elif operate(r, broker, db, version) and plan.station == "test":
                return version, plan.case
        finally:
            try:
                api.logout()
                r.event("logout", result="returned")
            finally:
                if broker is not None and broker.feed and broker.feed.release_stream:
                    broker.feed.release_stream()
