"""Local conditional-order examples. The card definitions also drive the author schema and UI."""

from decimal import Decimal

from .card_program import ProgramError

SOURCE = "smart-tw"
SOURCE_TITLE = "智慧單範例・跨日合成行情"
CARDS, PORTS, EFFECTS, SERVICES = {}, {}, {}, {}
FIELDS = {
    "takeTicks": ("停利格數", 2, 1, 20, 1, "格"),
    "lossTicks": ("停損格數", 2, 1, 20, 1, "格"),
    "price": ("觸發價", 102, 1, 300, 0.1, "元"),
    "below": ("比較方向", 0, 0, 1, 1, "選項"),
    "volume": ("當日累計量", 6, 1, 500, 1, "張"),
    "percent": ("漲跌幅門檻", 2, 0.1, 30, 0.1, "%"),
    "limit": ("委託限價", 104, 1, 300, 0.1, "元"),
    "lots": ("委託張數", 1, 1, 10, 1, "張"),
    "take": ("停利價", 103, 1, 300, 0.1, "元"),
    "loss": ("停損價", 96, 1, 300, 0.1, "元"),
    "activation": ("啟動價", 103, 1, 300, 0.1, "元"),
    "gap": ("回落金額", 3, 0.1, 80, 0.1, "元"),
    "fall": ("回落幅度", 3, 0.1, 90, 0.1, "%"),
    "second": ("B 觸發價", 71, 1, 300, 0.1, "元"),
    "secondPct": ("B 漲幅", 1, 0.1, 30, 0.1, "%"),
    "age": ("行情最長年齡", 60, 0, 600, 1, "秒"),
    "target": ("總目標", 5, 1, 50, 1, "張"),
    "daily": ("每日上限", 3, 1, 50, 1, "張"),
    "batch": ("每次張數", 2, 1, 20, 1, "張"),
    "start": ("開始時間（09:00 後分鐘）", 2, 0, 15, 1, "分"),
    "interval": ("分批間隔", 2, 1, 15, 1, "分"),
    "parts": ("時段數", 3, 1, 10, 1, "段"),
    "minute": ("13 點出場分鐘", 20, 20, 27, 1, "分"),
    "shares": ("預覽股數", 100, 1, 999, 1, "股"),
    "cooldown": ("通知冷卻", 180, 0, 3600, 1, "秒"),
    "period": ("一分 K 均線週期", 3, 2, 10, 1, "根"),
    "industry": ("產業組別", 1, 1, 2, 1, "選項"),
    "yVolume": ("昨日最低成交量", 2000, 0, 10000, 1, "張"),
    "min": ("最低股價", 50, 1, 300, 0.1, "元"),
    "count": ("最多檔數", 2, 1, 4, 1, "檔"),
    "entryMinute": ("09 點起算分鐘", 3, 0, 59, 1, "分"),
    "priority": ("同時命中", 0, 0, 1, 1, "選項"),
    "days": ("有效交易日數", 3, 1, 3, 1, "日"),
}

POOL = {"pool": "PoolSnapshot"}
POSITION = {"positions": "AccountPositionView"}
SIGNAL = {"signal": "ConditionalSignal"}
ORDER = {"order": "OrderProgress"}
INTENT = {"intent": "Intent"}
NOTICE = {"notification": "Notification"}
CLOCK = {"calendar": "TradingCalendar"}


def define(key, title, fields, description, inputs, outputs, effect, services):
    params = []
    for name in fields.split():
        label, value, low, high, step, unit = FIELDS[name]
        params.append(dict(key=name, label=label, value=str(value), min=low, max=high, step=step, unit=unit))
        if name == "below":
            params[-1]["options"] = (
                {"0": "上穿", "1": "下穿"}
                if key == "maCross"
                else ({"0": "漲幅", "1": "跌幅"} if key == "changeGate" else {"0": "大於等於", "1": "小於等於"})
            )
        elif name == "industry":
            params[-1]["options"] = {"1": "電子", "2": "金融"}
        elif name == "priority":
            params[-1]["options"] = {"0": "價格優先", "1": "時間優先"}
    CARDS[key] = {"title": title, "fields": params, "kind": "智慧單", "description": description, "source": SOURCE}
    PORTS[key] = (inputs, outputs)
    SERVICES[key] = tuple(services.split())
    EFFECTS[key] = effect


for key, title, fields, description in [
    ("priceGate", "單一觸價", "price below", "檢查股池內有成交量的當筆價格，達標即鎖定一檔。"),
    ("totalGate", "單一觸量", "volume", "當日累計成交張數達標，零量與試撮不計。"),
    ("changeGate", "當日價差百分比", "percent below", "以合成參考價計算當日漲幅或跌幅，缺參考價時等待。"),
    ("alternative", "二擇一進場", "price loss volume", "突破且累計量足夠，或回落至第二價位，兩支互斥。"),
    ("allGate", "價量同時達標", "price volume age", "同一標的同時滿足成交價與當日累計量，兩筆資料都必須新鮮。"),
    ("anyGate", "擇一價量條件", "price volume age", "成交價或當日累計量任一達標便鎖定分支。"),
    ("crossSymbol", "看 A 下 B", "price", "監看 DEMO-A，達價後檢查 DEMO-B 的有效行情與委託資格。"),
    (
        "spider",
        "八條件組合",
        "price volume percent entryMinute second secondPct age",
        "A 的價格、總量、漲幅、時間，與 B 的價格、漲幅、非試撮及行情新鮮度全部成立後，檢查 C。",
    ),
    ("maCross", "均線穿越", "period below", "每根一分 K 收線後比較前後均線。0 為上穿，1 為下穿，暖機不足時等待。"),
]:
    define(key, title, fields, description, POOL, SIGNAL, "signal", "TradeTick Clock")
define(
    "limitBuy",
    "條件限價買進",
    "limit lots",
    "訊號成立後只建一筆紙上買單，由後續符合限價的行情撮合。",
    SIGNAL,
    ORDER,
    "paper_order",
    "TradeTick OrderAcknowledgment",
)
for key, title, fields, description in [
    ("ocoExit", "二擇一出場", "take loss lots", "先命中停利或停損的分支鎖定，原單部分成交時另一支也不會啟動。"),
    (
        "trailPoints",
        "移動出場・固定點差",
        "activation gap lots",
        "啟動後追蹤已確認最高成交價，跌回指定金額時出場。",
    ),
    (
        "trailPercent",
        "移動出場・百分比",
        "activation fall lots",
        "啟動後從最高成交價按百分比回落，依觸發當筆價格建立限價單。",
    ),
    ("clockExit", "限時出場", "minute lots", "到達指定時間後，依可用部位及盤中成交行情出場。"),
    (
        "threeExit",
        "停利／停損／時間三擇一",
        "take loss minute priority lots",
        "先命中即鎖定，同一格價位和時間同時成立時依優先序擇一。",
    ),
]:
    define(
        key, title, fields, description, POSITION, INTENT, "paper_order", "TradeTick Clock AccountPositionSnapshot"
    )
define(
    "ocoChild",
    "母單成交後二擇一出場",
    "takeTicks lossTicks",
    "接一張限價買進。只用該筆確認成交價逐格算停利、停損。後續成交先碰哪側就鎖定一筆限價賣單，未成交可能留倉。",
    ORDER,
    INTENT,
    "paper_order",
    "TradeTick ConfirmedFill",
)
for key, title, description in [
    ("fullChild", "母單滿額後啟動子卡", "母單全部成交才開始監看子卡出場價，部分成交不會提前啟動。"),
    ("fillChild", "逐筆成交分量反向", "逐筆核對母單實際成交量，只對尚未反向處理的已成交張數出場。"),
]:
    define(key, title, "take", description, ORDER, INTENT, "paper_order", "TradeTick ConfirmedFill")

define(
    "calendarTW",
    "合成交易日曆",
    "days",
    "三個合成交易日，中間穿插休市。有效期按交易日計。",
    {},
    CLOCK,
    "signal",
    "Clock",
)
TIMED = {
    "onceTrigger": (14, "長效至首次觸發", "price limit", "第一次觸發就停止新增，即使當日沒有成交。"),
    "onceFill": (15, "長效至首次成交", "price limit", "首次實際成交前可以於下一個有效交易日再試。"),
    "untilFull": (16, "長效至成交滿額", "price", "每日依可用量與目標剩餘量安排一次，達到總量即停止。"),
    "dailyLots": (17, "每日固定量", "batch", "有效交易日各送一次，休市日不補單。"),
    "timeSlices": (18, "定時分批", "start interval parts", "首日均分目標，餘數由前段承接。錯過時段不補送。"),
    "lotSlices": (19, "定量分批", "start interval parts batch", "首日按間隔送固定張數，最後一批截到剩餘量。"),
}
for key, (_, title, fields, description) in TIMED.items():
    define(
        key,
        title,
        "target daily " + fields,
        description,
        CLOCK,
        INTENT,
        "paper_order",
        "Clock TradeTick ConfirmedFill",
    )
define(
    "oddPreview",
    "盤中零股條件預覽",
    "price shares",
    "只讀合成零股行情，以股為單位。排除同代碼整股事件，只預覽，不產生整股委託。",
    {},
    NOTICE,
    "local_notification",
    "OddLotTick",
)
define(
    "volumePool",
    "昨日成交量排名",
    "yVolume count",
    "先過濾昨日成交量，再按量由高到低取前幾檔，同量依代碼排序。",
    {},
    POOL,
    "selection",
    "Universe Clock",
)
define(
    "sectorPool",
    "前日價量與產業篩選",
    "industry min yVolume count",
    "以已公布的前日成交量、價格與產業組別篩選並排名。",
    {},
    POOL,
    "selection",
    "Universe Clock",
)
define(
    "rollingPool",
    "盤中股池更新",
    "count",
    "盤中更新固定清單，移除的標的不再觸發新訊號，保留已建立的委託。",
    {},
    POOL,
    "selection",
    "Universe Clock",
)
define(
    "priceNotice",
    "達標只通知",
    "price cooldown",
    "達到門檻只留下本機通知，同標的在冷卻期內不重複提示。",
    POOL,
    NOTICE,
    "local_notification",
    "TradeTick Clock",
)
define(
    "breakoutNotice",
    "候選股池價量突破",
    "price volume cooldown",
    "只對股池內有新鮮成交且當日總量達標的標的發出本機通知。",
    POOL,
    NOTICE,
    "local_notification",
    "TradeTick Clock",
)
define(
    "riskNotice",
    "持倉與風險事件提醒",
    "percent cooldown",
    "按持倉成本回落、失聯及待核對事件分別去重，僅發本機通知。",
    POSITION,
    NOTICE,
    "local_notification",
    "TradeTick AccountPositionSnapshot Clock",
)


def validate(key, values, path):
    if key in {"ocoExit", "threeExit", "alternative"}:
        upper = values["price" if key == "alternative" else "take"]
        if Decimal(upper) <= Decimal(values["loss"]):
            raise ProgramError("INVALID_RANGE", path, "上方門檻須高於下方門檻。")
    if key in {"timeSlices", "lotSlices"}:
        if int(values["start"]) + (int(values["parts"]) - 1) * int(values["interval"]) > 59:
            raise ProgramError("INVALID_RANGE", path, "最後一段須在 09:59 前或當下。")


def requires_smart(deck):
    return any(n["card"] in CARDS for n in deck["cards"])


def examples(cards, ports, schema, scope):
    """Single source for pinned examples, following the same authoring rules as custom graphs."""

    def build(index, title, group, chain, summary, **overrides):
        nodes, wires = [], []
        for node_id, key in chain:
            values = {field["key"]: field["value"] for field in cards[key]["fields"]}
            values.update({k: str(v) for k, v in overrides.get(node_id, {}).items()})
            if nodes:
                upstream = nodes[-1]
                input_port, kind = next(iter(ports[key][0].items()))
                output = (
                    "receipt"
                    if kind == "StageReceipt"
                    else next(k for k, v in ports[upstream["card"]][1].items() if v == kind)
                )
                wires.append(
                    {"from": {"card": upstream["id"], "port": output}, "to": {"card": node_id, "port": input_port}}
                )
            nodes.append(dict(id=node_id, card=key, values=values))
        return {
            "schema": schema,
            "id": index if isinstance(index, str) else f"tw-c{index:02}",
            "version": 1,
            "name": title,
            "scope": dict(scope),
            "cards": nodes,
            "connections": wires,
            "presentation": {"summary": f"智慧單範例・{group}｜{summary}"},
        }

    pool = ("pool", "watchlist")
    owned = ("inventory", "inventory")
    entry = ("entry", "limitBuy")
    yield build(
        "entry-oco", "觸價進場與成交後二擇一", "成交後出場",
        [pool, ("signal", "priceGate"), entry, ("child", "ocoChild")],
        "達 102 元以 104 元限價模擬買一張，依實際成交價上下各兩格擇一出場。",
        pool={"count": 1}, entry={"lots": 1, "limit": 104},
    )
    for i, key in [
        (1, "priceGate"),
        (2, "totalGate"),
        (3, "changeGate"),
        (5, "alternative"),
        (8, "allGate"),
        (9, "anyGate"),
        (10, "crossSymbol"),
        (11, "spider"),
        (24, "maCross"),
    ]:
        yield build(
            i,
            CARDS[key]["title"],
            "進場與多條件",
            [pool, ("signal", key), entry],
            CARDS[key]["description"],
            pool={"count": 2 if i == 11 else 1},
            entry={"limit": {10: 72, 11: 62}.get(i, 104)},
        )
    for i, key in [(4, "ocoExit"), (6, "trailPoints"), (7, "trailPercent"), (20, "clockExit"), (21, "threeExit")]:
        yield build(
            i,
            CARDS[key]["title"],
            "出場與保護",
            [owned, ("exit", key)],
            "以 DEMO-A 的已分配部位示範。" + CARDS[key]["description"],
            exit={"lots": 2},
        )
    for i, key in [(12, "fullChild"), (13, "fillChild")]:
        yield build(
            i,
            CARDS[key]["title"],
            "母子單",
            [pool, ("signal", "priceGate"), entry, ("child", key)],
            CARDS[key]["description"],
            entry={"lots": 3},
        )
    for key, (i, title, _, summary) in TIMED.items():
        yield build(
            i,
            title,
            "長效與分批",
            [("calendar", "calendarTW"), ("schedule", key)],
            summary,
            calendar={"days": 1 if i >= 18 else 3},
            schedule={
                "daily": 5 if i >= 18 else 3,
                **(
                    {14: {"limit": 102}, 15: {"limit": 102}, 19: {"start": 2, "interval": 5, "batch": 3}}.get(
                        i, {}
                    )
                ),
            },
        )
    yield build(
        22,
        "盤中零股條件卡",
        "零股預覽",
        [("preview", "oddPreview"), ("record", "journal")],
        CARDS["oddPreview"]["description"],
    )
    for i, title, selection, notice in [
        (23, "達標只通知", "watchlist", "priceNotice"),
        (25, "固定清單選股", "watchlist", "breakoutNotice"),
        (26, "流動性篩選與排名", "volumePool", "breakoutNotice"),
        (27, "前日價量與產業池", "sectorPool", "breakoutNotice"),
        (28, "盤中股池更新", "rollingPool", "priceNotice"),
        (29, "候選股池價量突破", "liquidity", "breakoutNotice"),
        (30, "持倉與風險事件提醒", "inventory", "riskNotice"),
    ]:
        settings = {25: {"count": 2}, 26: {"count": 1}, 28: {"count": 1}}.get(i, {})
        yield build(
            i,
            title,
            "選股與警示",
            [("pool", selection), ("alert", notice)],
            cards[selection].get("description", "") + CARDS[notice]["description"],
            pool=settings,
            alert={"price": 70} if i == 28 else {},
        )
