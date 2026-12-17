"""Calendar and slicing challenges derived from the two wired card instances."""

from datetime import date
from decimal import Decimal

from .workshop_tape import Case, Order, Trade, grid_for


def calendar_days(data, count):
    # This synthetic tape includes a Saturday between the second and third
    # sessions. Do not ask the scheduler which days it actually accepted.
    days = dict.fromkeys(f.get("day", data.date) for f in data.frames)
    return [d for d in days if date.fromisoformat(d).weekday() < 5][:count]


def schedule_cases(data, calendar, spec):
    card, p = spec["card"], spec["values"]
    target, cap = int(p["target"]), int(p["daily"])
    days = calendar_days(data, int(calendar["values"]["days"]))
    sliced = card in ("lotSlices", "timeSlices")
    grid = grid_for(data.date)
    limit = Decimal(p["limit"]) if "limit" in p else None
    threshold = Decimal(p.get("price", 100))
    hit = next((v for v in grid if v >= threshold), None)
    miss = next((v for v in reversed(grid) if v < threshold), None)
    expensive = next((v for v in grid if limit and v > limit and v >= threshold), None)
    price = hit or grid[-1]
    gaps, cases = [], []
    if hit is None or (limit is not None and hit > limit):
        gaps.append("合成價帶內沒有同時達到觸發價且可按限價成交的行情。")
    if len(days) != int(calendar["values"]["days"]):
        gaps.append("合成日曆未涵蓋完整有效期。")

    if sliced:
        count = int(p["parts"])
        slots = [
            f"{data.date} 09:{int(p['start']) + i * int(p['interval']):02d}" for i in range(count)
        ]
        quotient, extra = divmod(target, count)
        sizes = [
            int(p["batch"]) if card == "lotSlices" else quotient + int(i < extra)
            for i in range(count)
        ]
    else:
        # Deliberately include closed and expired days in the input challenges.
        slots = [f"{f['day']} 09:04" for f in data.frames if f["at"] == "09:04"]
        sizes = [int(p.get("batch", target))] * len(slots)

    def challenge(name, prices, volumes):
        trades, orders, fills, limits = [], [], [], []
        filled, submitted = 0, {}
        for at, wanted, tick, volume in zip(slots, sizes, prices, volumes, strict=True):
            trades.append(Trade(at, tick, volume))
            day = at.split()[0]
            if day not in days or not volume or ("price" in p and tick < threshold):
                continue
            if (card == "onceTrigger" and orders) or (card == "onceFill" and filled):
                continue
            # The daily ceiling counts requests, the overall goal counts fills.
            amount = min(wanted, cap - submitted.get(day, 0), target - filled)
            if amount <= 0:
                continue
            submitted[day] = submitted.get(day, 0) + amount
            quantity = min(volume, amount) if limit is None or tick <= limit else 0
            orders.append(Order("buy", amount, quantity, at))
            limits.append(limit if limit is not None else tick)
            if quantity:
                fills.append((at, "buy", quantity))
                filled += quantity
        cases.append(
            Case(name, tuple(trades), tuple(orders), fills=tuple(fills), limits=tuple(limits))
        )

    n = len(slots)
    prices = [price] * n
    liquid = [target] * n
    challenge("schedule_fill", prices, liquid)
    if any(min(size, cap) > 1 for size in sizes):
        challenge("schedule_thin", prices, [1] * n)
    challenge("missed_slot", prices, [0] + liquid[1:])
    if sliced:
        challenge("outside_slots", prices, [0] * n)
    else:
        challenge("calendar_closed", prices, [0 if s.split()[0] in days else target for s in slots])
    if "price" in p:
        if miss is not None:
            challenge("schedule_below", [miss] * n, liquid)
        else:
            gaps.append("合成價帶內沒有低於排程觸發價的反例。")
    if limit is not None:
        if expensive is None:
            gaps.append("合成價帶內未能驗證觸發後限價落空。")
        else:
            challenge("retry_after_miss", [expensive] + prices[1:], liquid)
    return cases, gaps
