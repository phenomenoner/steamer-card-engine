"""Server-owned SuperPy TW simulator contract. Never accept client-declared capabilities."""

from datetime import date
from decimal import Decimal

from . import smart_catalog
from .card_program import ProgramError, digest
from .taiwan_market import BOARD_LOT, stock_tick

TARGET = "superpy-tw-local/v1"
SMART = "superpy-sim"
BASIC = "superpy-basic"
SOURCES = {SMART: "SuperPy 本機模擬・跨日智慧單", BASIC: "SuperPy 本機模擬・基本行情"}
# Only these specific routes have a consumer in the simulator.
ROD = frozenset("touch volume limitBuy ocoChild ocoExit trailPoints trailPercent clockExit threeExit".split())
IOC = frozenset(
    "exit timed fullChild fillChild onceTrigger onceFill untilFull dailyLots timeSlices lotSlices".split()
)
LOCAL = frozenset(
    (
        "liquidity watchlist inventory intraday journal priceGate totalGate changeGate alternative "
        "allGate anyGate crossSymbol spider maCross calendarTW oddPreview volumePool sectorPool "
        "rollingPool priceNotice breakoutNotice riskNotice"
    ).split()
)
FEEDS = {
    "TradeTick": "SWQuote.subscribe(odd=False) / MatchInfo",
    "TotalVolume": "SWQuote / TotalMatchInfo",
    "OddLotTick": "SWQuote.subscribe(odd=True) / MatchInfo",
    "Universe": "本機清單與合成商品檔",
    "Reference": "Order.contract / ref_price",
    "Daily": "Data.get / 前日合成價量",
    "Industry": "Order.contract / category",
    "ClosedMinute": "本機已收線一分 K",
    "Clock": "本機交易日曆與時鐘",
    "RiskEvent": "本機連線及待核對狀態（合成事件）",
    "AccountPositionSnapshot": "Account.InventorySum",
    "ConfirmedFill": "Account.ExecReport",
    "OrderAcknowledgment": "Order.set_event + Account.OrderReport",
    "Order": "Order.create_order",
}
EXTRAS = {
    "liquidity": ("Daily",),
    "volumePool": ("Daily",),
    "sectorPool": ("Daily", "Industry"),
    "changeGate": ("Reference",),
    "spider": ("Reference", "TotalVolume"),
    "maCross": ("ClosedMinute",),
    "crossSymbol": ("Reference",),
    "intraday": ("AccountPositionSnapshot",),
    "riskNotice": ("RiskEvent",),
    **{k: ("TotalVolume",) for k in ("totalGate", "allGate", "anyGate", "alternative", "breakoutNotice")},
}
UNSUPPORTED = "此模擬器未接五檔放空與回補，請改用現股買進或庫存出場。舊組合可另用紙上回放。"
HINTS = {
    "ocoChild": "只接一張限價買進，依該母單確認成交價計算格數，模擬本機觸發後送一筆 ROD。",
    "timed": "基本行情最後可用成交在 13:23，跨日行情為 13:21。",
    "clockExit": "跨日行情只提供 13:20、13:21 的尾盤成交。",
    "threeExit": "跨日行情只提供 13:20、13:21 的尾盤成交。",
    "timeSlices": "所有分批時點須落在 09:01～09:12。",
    "lotSlices": "所有分批時點須落在 09:01～09:12。",
    "spider": "請用同時涵蓋 A 與 B 的股池。達標後檢查 C 的行情。",
    "limitBuy": "同一母單最多接一張反向子卡。限價須符合普通股跳動單位。",
    "oddPreview": "只預覽，不可與整股委託放在同一組。",
}
RULES = digest([TARGET, "name-v1", sorted(ROD), sorted(IOC), sorted(LOCAL), FEEDS, EXTRAS, SOURCES, HINTS])


def order_name(intent_id: str) -> str:
    """The broker strategy tag is not an order identity. Keep the full ID in the ledger."""
    return digest(["steamer-tw-v1", intent_id])[:16]


def check_name(name: str) -> None:
    if not isinstance(name, str) or not (1 <= len(name) <= 16 and name.isascii() and name.isalnum()):
        raise ProgramError("SUPERPY_NAME", "order.name", "策略代號須為 1 至 16 個半形英數字元。")


def describe():
    return dict(
        target=TARGET,
        revision=RULES,
        live=False,
        sources=SOURCES,
        services=FEEDS,
        market="TW",
        session=BOARD_LOT,
        order_cond="CASH",
        odd_lot="notification_only",
        limits=[
            "只用合成商品與模擬帳戶",
            "整股限價 ROD 或 IOC，數量用張",
            "限價依台股普通股跳動單位驗證，觸發價另依卡牌欄位規則",
            "模擬 IOC 只接受 09:00 至 13:25 前的盤中成交，排除試撮",
            "零股只提供本機預覽",
            "不支援放空、融券、期貨、實單及外部通知",
        ],
    )


def card_info(key, services):
    tif = "ROD" if key in ROD else "IOC" if key in IOC else None
    required = set(services) | set(EXTRAS.get(key, ()))
    if tif:
        required.update(("Order", "OrderAcknowledgment", "ConfirmedFill"))
    missing = sorted(required - FEEDS.keys())
    reason = None
    if key not in LOCAL | ROD | IOC:
        reason = (
            UNSUPPORTED
            if key in {"shortPool", "imbalance", "short", "ownership", "cover"}
            else "此卡尚無 SuperPy 模擬接線。"
        )
    elif missing:
        reason = "缺少資料介面：" + "、".join(missing)
    return dict(
        supported=not reason,
        reason=reason,
        hint=HINTS.get(key),
        requires=sorted(required),
        tif=tif,
        route="unavailable"
        if reason
        else "cash_order"
        if tif
        else "odd_preview"
        if key == "oddPreview"
        else "local",
    )


def check_price(value, path, day="2026-12-09"):
    try:
        price = Decimal(str(value))
    except ArithmeticError as exc:
        raise ProgramError("BAD_LIMIT", path, "請輸入有效的正數委託價。") from exc
    if not price.is_finite() or price <= 0 or price > 1_000_000:
        raise ProgramError("BAD_LIMIT", path, "請輸入有效的正數委託價。")
    step = stock_tick(price, "TWSE", date.fromisoformat(day))
    if price % step:
        raise ProgramError(
            "SUPERPY_PRICE_STEP", path, f"模擬普通股在此價位的限價須為 {step} 元的倍數。觸發價可以另設。"
        )


def check_card(key, services, values, path):
    info = card_info(key, services)
    if not info["supported"]:
        raise ProgramError("SUPERPY_UNSUPPORTED_CARD", path + ".card", info["reason"])
    if "limit" in values:
        check_price(values["limit"], path + ".values.limit")
    if key in {"timeSlices", "lotSlices"}:
        last = int(values["start"]) + (int(values["parts"]) - 1) * int(values["interval"])
        if int(values["start"]) < 1 or last > 12:
            raise ProgramError(
                "SUPERPY_SLOT_UNAVAILABLE",
                path + ".values.start",
                "跨日模擬只提供 09:01～09:12 的分批行情，請調整起始、間隔或段數。",
            )
    if key == "timed" and int(values["minute"]) > 23:
        raise ProgramError(
            "SUPERPY_CLOCK_UNAVAILABLE",
            path + ".values.minute",
            "基本行情最後一筆盤中成交在 13:23。收盤試撮不供 IOC 使用。",
        )
    if key in {"clockExit", "threeExit"} and int(values["minute"]) > 21:
        raise ProgramError(
            "SUPERPY_CLOCK_UNAVAILABLE", path + ".values.minute", "這份合成行情只提供 13:20、13:21 的尾盤成交。"
        )
    return info


def inspect_plan(plan, *, source=None, path="deck"):
    if plan["scope"].get("market") != "TW" or plan["scope"].get("session") != BOARD_LOT or not plan["executable"]:
        raise ProgramError("SUPERPY_SESSION", path + ".scope", "請使用台股整股策略。零股只可透過獨立預覽卡讀取。")
    cards = plan["cards"]
    smart = smart_catalog.requires_smart(plan)
    selected = source or (SMART if smart else BASIC)
    if selected not in SOURCES or smart and selected != SMART:
        raise ProgramError("SUPERPY_SOURCE", path + ".source", "請選擇 SuperPy 本機模擬・跨日智慧單。")
    by_id = {n["id"]: n for n in cards}
    wires = plan["connections"]
    routes = {}
    required = set()
    order_nodes = []
    for i, n in enumerate(cards):
        key = n["card"]
        node_path = f"{path}.cards.{i}"
        info = check_card(key, n["services"], n["values"], node_path)
        if key == "timed" and selected == SMART and int(n["values"]["minute"]) > 21:
            raise ProgramError(
                "SUPERPY_CLOCK_UNAVAILABLE", node_path + ".values.minute", "跨日行情最後一筆盤中成交在 13:21。"
            )
        if (n["effect"] == "paper_order") != bool(info["tif"]):
            raise ProgramError("SUPERPY_EFFECT", node_path + ".card", "卡牌效果與模擬委託路徑不符。")
        routes[n["id"]] = info["route"]
        required.update(info["requires"])
        if info["tif"]:
            order_nodes.append(n["id"])
        outgoing = [w for w in wires if w["from"]["card"] == n["id"]]
        if n["effect"] == "signal" and not outgoing:
            raise ProgramError(
                "SUPERPY_UNUSED_SIGNAL", node_path, f"{n['id']} 沒有接收訊號的卡牌。請接買進、排程或紀錄卡。"
            )
        if key == "limitBuy" and sum(w["from"]["port"] == "order" for w in outgoing) > 1:
            raise ProgramError(
                "SUPERPY_DUPLICATE_CHILD", node_path, "同一母單成交量只能交給一張反向子卡，請擇一。"
            )
        if key == "spider":
            pool = next(by_id[w["from"]["card"]] for w in wires if w["to"]["card"] == n["id"])
            if int(pool["values"]["count"]) < 2 or pool["card"] == "sectorPool":
                raise ProgramError(
                    "SUPERPY_PAIR_REQUIRED", node_path, "八條件需要同時監看 A、B，請用至少兩檔的自選股池。"
                )
    if order_nodes and "odd_preview" in routes.values():
        raise ProgramError(
            "SUPERPY_ODD_PREVIEW_ONLY", path + ".cards", "零股僅提供本機預覽。請把整股交易拆成另一個組合。"
        )
    return dict(
        target=TARGET,
        revision=RULES,
        source=selected,
        live=False,
        requires=sorted(required),
        routes=routes,
        order_nodes=order_nodes,
        mode="cash_order" if order_nodes else "odd_preview" if "odd_preview" in routes.values() else "local",
    )
