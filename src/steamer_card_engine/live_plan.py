"""One explicitly bounded TWSE cash-stock acceptance attempt. No broker imports."""

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_CEILING, Decimal
from hashlib import sha256
import json
import re

from .taiwan_market import move_stock_ticks

TZ = timezone(timedelta(hours=8))
LOT = 1000
START = time(9, 1)
LAST_ENTRY = time(13, 18)
END = time(13, 24)
STATIONS = {"test": "凱基測試站", "production": "正式站實單"}
CASES = {
    "A": "委託、降一格改價與撤餘",
    "B": "限價進場與二擇一出場",
    "C": "向上穿越進場與二擇一出場",
}
D = Decimal
BOOK_DAY = date(2026, 12, 11)


class Blocked(Exception):
    """Only pass constant, operator-safe messages to this exception."""


def taipei():
    return datetime.now(TZ)


def day_preset(day):
    """Historical fixtures only. No active production day is preset in this branch."""
    if day not in (date(2026, 12, 10), BOOK_DAY):
        return None
    return dict(
        preset=f"{day:%Y%m%d}-TWSE-6116",
        station="production",
        case="B",
        symbol="6116",
        limit="11.30",
        trigger=None,
        profit=2,
        loss=2,
        hold=30,
        cash=11500,
        budget=500,
        turnover=25000,
        attempts=1,
        **({"expiry": "book"} if day == BOOK_DAY else {}),
    )


def canonical(doc):
    return json.dumps(
        doc, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    )


def digest(doc):
    return sha256(canonical(doc).encode()).hexdigest()


def step(value, ticks, day):
    return move_stock_ticks(value, ticks, "TWSE", day)


def money(value):
    return f"{value:.2f}"


def fee(price):
    return max(20, int((price * LOT * D("0.001425")).to_integral_value(ROUND_CEILING)))


def expense(buy, sell):
    """Reserve fees and full sale tax. Profit never replenishes the spending limit."""
    tax = int((sell * LOT * D(".003")).to_integral_value(ROUND_CEILING))
    return fee(buy) + fee(sell) + tax + int(max(0, buy - sell) * LOT)


def _price(value, day):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]?(?:\.[0-9]{1,2})?", value):
        raise ValueError("請輸入 9 至 12 元的有效限價，最多兩位小數。")
    price = D(value)
    if not D(9) <= price <= D(12):
        raise ValueError("這版只驗 9 至 12 元的上市一般股票。")
    try:
        return step(price, 0, day)
    except ValueError:
        raise ValueError("價格不符台股升降單位，10 元以上每格 0.05 元。") from None


@dataclass(frozen=True)
class Plan:
    day: date
    station: str
    case: str
    symbol: str
    limit: Decimal
    trigger: Decimal | None
    profit: int
    loss: int
    hold: int
    cash: int
    budget: int
    turnover: int
    attempts: int
    preset: str | None = None
    expiry: str | None = None

    @classmethod
    def parse(cls, data, day):
        if type(data) is not dict:
            raise ValueError("驗收設定格式錯誤。")
        if "preset" in data:
            if canonical(data) != canonical(day_preset(day)):
                raise ValueError("這份成交驗收設定已過期或被修改，請更新驗收中心。")
        elif set(data) != set(cls.__annotations__) - {"day", "preset", "expiry"}:
            raise ValueError("驗收設定欄位不完整或包含未允許的欄位。")
        station, case, symbol = (data[k] for k in ("station", "case", "symbol"))
        if any(type(v) is not str for v in (station, case, symbol)) or (
            station not in STATIONS or case not in CASES
        ):
            raise ValueError("請選擇站別和案例。")
        if station == "production" and case == "A":
            raise ValueError("改價與撤餘測速只在測試站執行。")
        if not re.fullmatch("[1-9][0-9]{3}", symbol) or symbol.startswith("91"):
            raise ValueError("請指定一檔四位數上市一般股票代號。")
        limit = _price(data["limit"], day)
        trigger = None
        if case == "C":
            trigger = _price(data["trigger"], day)
            if trigger > limit:
                raise ValueError("向上穿越門檻不能高於買進限價。")
        elif data["trigger"] is not None:
            raise ValueError("只有案例 C 使用穿越門檻。")
        bounds = {
            "profit": (2, 3),
            "loss": (2, 3),
            "hold": (10, 90),
            "cash": (1, 1000000),
            "budget": (1, 100000),
            "turnover": (1, 1000000),
            "attempts": (1, 3),
        }
        if not all(type(data[k]) is int and lo <= data[k] <= hi for k, (lo, hi) in bounds.items()):
            raise ValueError("請核對整數額度、2 或 3 格、10 至 90 秒持有期限及每日 1 至 3 次。")
        return cls(
            day,
            station,
            case,
            symbol,
            limit,
            trigger,
            **{k: data[k] for k in bounds},
            preset=data.get("preset"),
            expiry=data.get("expiry"),
        )

    @classmethod
    def restore(cls, data, day):
        """Only the private journal can restore a previously fixed quick price."""
        if "expiry" not in data:
            return cls.parse(data, day)
        original = cls.parse(day_preset(day), day)
        fixed = original.at_ask(_price(data.get("limit"), day))
        if canonical(fixed.data()) != canonical(data):
            raise Blocked("本機未結批次與當日原設定不符，請在券商端確認。")
        return fixed

    def profile_stamp(self):
        """Bind both the preview and its one permitted ask substitution to the same profile."""
        data = day_preset(self.day)
        if data:
            profile = Plan.parse(data, self.day)
            if self == profile or (
                self.expiry == "book"
                and self.limit <= profile.limit
                and self == profile.at_ask(self.limit)
            ):
                return profile.stamp
        return None

    def at_ask(self, ask):
        """Convert the preview ceiling to one immutable order price before consent."""
        if not self.preset or self.data() != day_preset(self.day):
            raise Blocked("預設驗收範圍不符，未取得送單授權。")
        if not D(9) <= ask <= self.limit or step(ask, 0, self.day) != ask:
            raise Blocked(f"即時賣一不在 9 至 {money(self.limit)} 元內，未送單。")
        return replace(self, limit=ask, preset=None)

    def data(self):
        data = asdict(self)
        data.pop("day")
        if not self.preset:
            data.pop("preset")
        if not self.expiry:
            data.pop("expiry")
        return {
            **data,
            "limit": money(self.limit),
            "trigger": money(self.trigger) if self.trigger else None,
        }

    @property
    def stamp(self):
        return digest([self.day.isoformat(), self.data()])

    def exits(self, fill, low=D("0.01")):
        return (
            step(fill, self.profit, self.day),
            step(fill, -self.loss, self.day),
            max(low, step(fill, -self.loss - 1, self.day)),
        )

    def estimate(self, high=None):
        # Enumerate every grid price where the fee, tax or stop step may differ.
        # Below 9 the 0.01 step stays constant and both fees/tax are non-increasing.
        worst = 0
        price = self.limit
        while price >= 9:
            target, _, floor = self.exits(price)
            worst = max(worst, expense(price, floor), expense(price, high or target))
            price = step(price, -1, self.day)
        target, stop, floor = self.exits(self.limit)
        return dict(
            reserve=worst,
            principal=int(self.limit * LOT) + fee(self.limit),
            notional=int((self.limit + (high or target)) * LOT),
            target=money(target),
            stop=money(stop),
            floor=money(floor),
            change=money(step(self.limit, -1, self.day)) if self.case == "A" else None,
        )

    def barriers(self, totals, high=None):
        est = self.estimate(high)
        reasons = []
        if self.attempts <= totals["attempts"]:
            reasons.append("當日進場次數已用完。")
        if self.budget < totals["cost"] + est["reserve"]:
            reasons.append("當日費損餘額不足。")
        if self.cash < est["principal"]:
            reasons.append("單筆資金不足以承擔整張交割與手續費。")
        if self.turnover < totals["turnover"] + est["notional"]:
            reasons.append("當日累計成交金額上限不足，須含出場。")
        return reasons

    def check_clock(self, now, entry=True):
        if (
            now.date() != self.day
            or now.weekday() >= 5
            or not START <= now.time() < (LAST_ENTRY if entry else END)
        ):
            raise Blocked(
                "超過本批交易日或時段。新進場限台北時間 09:01 至 13:18 前，13:24 前收尾。"
            )
