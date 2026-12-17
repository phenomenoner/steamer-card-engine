"""Independent price, volume, and cross-instrument challenges for conditional entries."""

from decimal import Decimal

from .workshop_tape import Case, Order, Trade, grid_for


GATES = ("totalGate", "changeGate", "alternative", "allGate", "anyGate", "crossSymbol", "spider")


def _instant(minute):
    return f"09:{minute:02d}"


def _at_least(grid, minimum):
    return next((p for p in grid if p >= minimum), None)


def _cross(card, values, entry, day):
    """Exercise observer A, an optional second observation B, and an independent target."""
    paired = card == "spider"
    target = "DEMO-C" if paired else "DEMO-B"
    a, b = grid_for(day), grid_for(day, 70)
    tradable = grid_for(day, 60) if paired else b
    threshold = (
        max(Decimal(values["price"]), 100 + Decimal(values["percent"]))
        if paired
        else Decimal(values["price"])
    )
    high = _at_least(a, threshold)
    second = (
        _at_least(
            b, max(Decimal(values["second"]), 70 + Decimal("0.7") * Decimal(values["secondPct"]))
        )
        if paired
        else None
    )
    minute = max(1, int(values.get("entryMinute", 1)))
    if minute >= 12 or high is None or (paired and second is None):
        return [], ["跨標的條件超出首日合成價帶或後續成交時段。"]
    # The two observed ticks have the same timestamp. The first can never be
    # used as a fill for the target, even when its price would be executable.
    at, after = _instant(minute), _instant(minute + 1)
    branch = "A 與 B 八條件全數成立" if paired else "A 觸價"
    signal = ("DEMO-A", at, branch)
    volume = int(values.get("volume", "1"))
    observed = [Trade("09:01", high, volume)]
    if paired:
        observed.append(Trade("09:01", second, 1, "DEMO-B"))
    limit, lots = Decimal(entry["limit"]), int(entry["lots"])
    buy = Order("buy", lots, lots, at)
    cases, gaps = [], []
    if a[0] < threshold:
        off = (Trade("09:01", a[0], volume), *observed[1:])
        cases.append(Case("observe_below", off, (), fills=(), target=target))
    else:
        gaps.append("價帶內無法使 A 不達標。")
    if paired:
        if b[0] < second:
            off = (observed[0], Trade("09:01", b[0], 1, "DEMO-B"))
            cases.append(Case("second_below", off, (), fills=(), target=target))
        else:
            gaps.append("價帶內無法使 B 不達標。")
    fill = next((p for p in reversed(tradable) if p <= limit), None)
    if fill is None:
        return cases, gaps + [f"{target} 合成行情無法低於或等於委託價。"]
    before = (*observed, Trade(at, fill, lots, target))
    cases.append(
        Case(
            "cross_entry",
            before + (Trade(after, fill, lots, target),),
            (buy,),
            fills=((after, "buy", lots),),
            target=target,
            signal=signal,
        )
    )
    if tradable[-1] > limit:
        cases.append(
            Case(
                "cross_missed",
                before + (Trade(after, tradable[-1], lots, target),),
                (Order("buy", lots, 0, at),),
                fills=(),
                target=target,
                signal=signal,
            )
        )
    else:
        gaps.append(f"{target} 合成行情沒有高於委託價的成交。")
    if lots > 1 and minute + 2 <= 12:
        final = _instant(minute + 2)
        cases.append(
            Case(
                "cross_split",
                before + (Trade(after, fill, 1, target), Trade(final, fill, lots - 1, target)),
                (buy,),
                fills=((after, "buy", 1), (final, "buy", lots - 1)),
                target=target,
                signal=signal,
            )
        )
    return cases, gaps


def gate_cases(card, values, entry, day):
    if card in {"crossSymbol", "spider"}:
        return _cross(card, values, entry, day)
    grid = grid_for(day)
    limit, lots = Decimal(entry["limit"]), int(entry["lots"])
    fill = next((p for p in reversed(grid) if p <= limit), None)
    if fill is None:
        return [], ["限價以下沒有可驗成交的合成價位。"]
    cases, gaps = [], []

    def triggered(name, path, branch, *, test_unfilled=False):
        minute = len(path)
        at, after = _instant(minute), _instant(minute + 1)
        signal = "DEMO-A", at, branch
        cases.append(
            Case(
                name,
                path + (Trade(after, fill, lots),),
                (Order("buy", lots, lots, at),),
                fills=((after, "buy", lots),),
                signal=signal,
            )
        )
        if test_unfilled:
            if grid[-1] > limit:
                cases.append(
                    Case(
                        "no_fill",
                        path + (Trade(after, grid[-1]),),
                        (Order("buy", lots, 0, at),),
                        fills=(),
                        signal=signal,
                    )
                )
            else:
                gaps.append("價帶內無法讓限買單落空。")

    amount = int(values.get("volume", 1))
    if card == "totalGate":
        step = Trade("09:01", Decimal(100), amount)
        triggered("total_hit", (step,), f"當日累計 {amount} 張", test_unfilled=True)
        if amount > 1:
            triggered(
                "cumulative",
                (Trade("09:01", Decimal(100), amount - 1), Trade("09:02", Decimal(100), 1)),
                f"當日累計 {amount} 張",
            )
        return cases, gaps
    if card == "changeGate":
        below = values["below"] == "1"
        pct = Decimal(values["percent"])
        threshold = 100 - pct if below else 100 + pct
        hit = (
            next((p for p in reversed(grid) if p <= threshold), None)
            if below
            else _at_least(grid, threshold)
        )
        cases.append(Case("flat", (Trade("09:01", Decimal(100)),), (), fills=()))
        if hit is None:
            return cases, ["漲跌幅超出合成價帶。"]
        triggered(
            "change_hit",
            (Trade("09:01", hit),),
            f"相對參考價變動 {hit - 100:.2f}%",
            test_unfilled=True,
        )
        return cases, gaps
    high = _at_least(grid, Decimal(values["price"]))
    if high is not None:
        label = "價量突破" if card == "alternative" else "價格與累計量"
        triggered("both_hit", (Trade("09:01", high, amount),), label, test_unfilled=True)
        if amount > 1:
            first = (Trade("09:01", high, amount - 1),)
            if card == "anyGate":
                triggered("price_only", first, "價格")
            else:
                triggered("cumulative", first + (Trade("09:02", high, 1),), label)
        elif card == "anyGate":
            gaps.append("量門檻為一張，每筆正式成交都達量，無法單驗價格。")
    else:
        gaps.append("價格門檻高於合成價帶。")
    if card == "alternative":
        loss = Decimal(values["loss"])
        low = next((p for p in reversed(grid) if p <= loss), None)
        if low is not None:
            triggered("alternative_loss", (Trade("09:01", low),), "回落達標")
        else:
            gaps.append("合成價帶無法觸及回落門檻。")
        idle = next((p for p in grid if loss < p < Decimal(values["price"])), None)
        if idle is not None:
            cases.append(Case("volume_only_wait", (Trade("09:01", idle, amount),), (), fills=()))
        else:
            gaps.append("價帶內沒有兩門檻之間的合法價位。")
    elif grid[0] < Decimal(values["price"]):
        path = (Trade("09:01", grid[0], amount),)
        if card == "anyGate":
            triggered("volume_only", path, "累計量")
        else:
            cases.append(Case("volume_only_wait", path, (), fills=()))
    else:
        gaps.append("合成價帶無法單驗量達標而價格未達。")
    return cases, gaps
