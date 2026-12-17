"""Input-driven probes for single-print conditions and closed-bar crossovers."""

from decimal import Decimal

from .workshop_observation_cases import selection
from .workshop_tape import Case, Order, Trade, grid_for, ticks


def touch_cases(data, pool, entry):
    p = entry["values"]
    minimum = Decimal(p["price"])
    lots, quantity = int(p["lots"]), int(p.get("quantity", 1))
    symbols = selection(data, pool)[0][1]
    grids = {r["symbol"]: grid_for(data.date, r["reference"]) for r in data.universe}
    prints = [
        (f["at"], {q["symbol"] for q in ticks(f)})
        for f in data.frames
        if f.get("day", data.date) == data.date and ticks(f)
    ]
    eligible = [s for s in symbols if s in prints[0][1] and grids[s][-1] >= minimum]
    if not eligible:
        return [], [f"{entry['id']}：入選標的沒有可達到門檻的合成成交。"]
    symbol = eligible[0]
    grid = grids[symbol]
    hit = next(v for v in grid if v >= minimum)
    times = [at for at, present in prints if symbol in present]
    first, second = times[:2]
    cases, gaps = [], []
    # Keep peers below their own trigger on every tick. An unreachable peer
    # does not justify inventing an out-of-band price for a negative case.
    peers = [Trade(first, grids[s][0], 1, s) for s in symbols if s != symbol and s in prints[0][1]]
    if any(step.price >= minimum for step in peers):
        return [], ["多檔同時達標，合成價帶無法隔離買進標的。"]
    if grid[0] < minimum:
        miss = next(v for v in reversed(grid) if v < minimum)
        cases.append(
            Case(
                "no_signal",
                (*peers, Trade(first, miss, quantity, symbol)),
                (),
                fills=(),
                target=symbol,
            )
        )
    else:
        gaps.append("合成價帶內無法產生低於條件價的反例。")
    if quantity > 1:
        cases.append(
            Case(
                "small_print",
                (*peers, *(Trade(t, hit, quantity - 1, symbol) for t in times)),
                (),
                fills=(),
                target=symbol,
            )
        )
    start = (*peers, Trade(first, hit, quantity, symbol))

    def submit(name, path, fills):
        filled = sum(row[2] for row in fills)
        cases.append(
            Case(
                name,
                start + path,
                (Order("buy", lots, filled, first),),
                fills=fills,
                target=symbol,
                signal=(symbol, first, None),
                limits=(hit,),
            )
        )

    submit("entry", (Trade(second, hit, lots, symbol),), ((second, "buy", lots),))
    if hit < grid[-1]:
        submit("no_fill", (Trade(second, grid[-1], 1, symbol),), ())
        if lots > 1:
            submit(
                "partial_expiry",
                (Trade(second, hit, 1, symbol), Trade(times[2], grid[-1], 1, symbol)),
                ((second, "buy", 1),),
            )
    else:
        gaps.append("觸發價已是合成價帶上緣，無法驗證限價落空。")
    return cases, gaps


def moving_average_cases(data, pool, gate, entry):
    symbols = selection(data, pool)[0][1]
    period = int(gate["values"]["period"])
    down = gate["values"]["below"] == "1"
    limit, lots = Decimal(entry["values"]["limit"]), int(entry["values"]["lots"])
    if not symbols:
        return [], ["股池為空，無法生成均線穿越。"]
    chosen = symbols[0]
    rows = [r for r in data.universe if r["symbol"] == chosen]
    times = [
        f["at"]
        for f in data.frames
        if f.get("closed") and any(t["symbol"] == chosen for t in ticks(f))
    ]
    if len(times) < period + 2 or not rows:
        return [], ["合成收線不足，無法觀察均線暖機、穿越與後續成交。"]
    ref = Decimal(str(rows[0]["reference"]))
    grid = grid_for(data.date, ref)
    fill = next((v for v in reversed(grid) if v <= limit), None)
    hi = next(v for v in grid if v > ref)
    lo = next(v for v in reversed(grid) if v < ref)
    anchor = [
        Trade(times[0], Decimal(str(r["reference"])), symbol=r["symbol"])
        for r in data.universe
        if r["symbol"] in symbols
        and any(
            t["symbol"] == r["symbol"] for f in data.frames if f["at"] == times[0] for t in ticks(f)
        )
    ]
    # Known equality for the full warm-up window, then a one-tick displacement.
    # No invocation of the production moving-average implementation.
    signal_at, fill_at = times[period : period + 2]
    cross = Trade(signal_at, lo if down else hi, symbol=chosen)
    cases = [
        Case("ma_flat", tuple(anchor), (), fills=(), target=chosen),
        Case(
            "ma_opposite",
            (*anchor, Trade(signal_at, hi if down else lo, symbol=chosen)),
            (),
            fills=(),
            target=chosen,
        ),
        Case(
            "ma_gap",
            (*anchor, Trade(times[period - 1], ref, 0, chosen), cross),
            (),
            fills=(),
            target=chosen,
        ),
    ]
    branch = "收線下穿均線" if down else "收線上穿均線"
    gaps = []

    def triggered(name, tick, amount):
        cases.append(
            Case(
                name,
                (*anchor, cross, Trade(fill_at, tick, lots, chosen)),
                (Order("buy", lots, amount, signal_at),),
                fills=((fill_at, "buy", amount),) if amount else (),
                target=chosen,
                signal=(chosen, signal_at, branch),
                limits=(limit,),
            )
        )

    if fill is not None:
        triggered("ma_cross", fill, lots)
    else:
        gaps.append("均線可觸發，限價低於合成價帶，無法生成成交。")
    if limit < grid[-1]:
        triggered("ma_unfilled", grid[-1], 0)
    else:
        gaps.append("限價涵蓋合成價帶，無法生成均線觸發後未成交的反例。")
    return cases, gaps
