"""Bounded open-loop synthetic load on the real offline replay and paper journal.

The queue and offered schedule are benchmark machinery, not product infrastructure.
No broker, network, SDK, session connection, or production account is used.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
from queue import Full, Queue
import sqlite3
import tempfile
import threading
import time

from steamer_card_engine.card_program import compile_plan, digest
from steamer_card_engine.offline_replay import OfflineReplay, check_target, profile_data, scenario_data
from steamer_card_engine.paper_store import PaperJournal

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "offline"


def percentiles(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)
    # Nearest-rank percentile, including the maximum at p100.
    return {f"p{p}": round(ordered[(len(ordered) * p + 99) // 100 - 1], 3)
            for p in (50, 95, 99)}


def run_case(artifact: dict, profile: dict, scenario: dict, database: Path,
             rate: int, capacity: int) -> dict:
    events = scenario["events"]
    queue: Queue = Queue(maxsize=capacity)
    sentinel = object()
    ready = threading.Event()
    errors: list[str] = []
    result: dict = {}
    samples: dict[str, list[float]] = {key: [] for key in
        ("offer_lateness", "queue_wait", "feed", "journal_append", "scheduled_to_commit")}
    max_depth = 0

    def consume() -> None:
        try:
            replay = OfflineReplay(artifact, profile, scenario)
            with closing(sqlite3.connect(database)) as db:
                journal = PaperJournal(db)
                writer = journal.claim("benchmark", digest([artifact["plan_id"], scenario]))
                ready.set()
                try:
                    seq = 0
                    while True:
                        item = queue.get()
                        if item is sentinel:
                            break
                        event, scheduled_ns, offered_ns = item
                        start = time.perf_counter_ns()
                        before = len(replay.trace)
                        replay.feed(event)
                        fed = time.perf_counter_ns()
                        journal.append(writer, seq, event, replay.trace[before:])
                        committed = time.perf_counter_ns()
                        samples["offer_lateness"].append((offered_ns - scheduled_ns) / 1e6)
                        samples["queue_wait"].append((start - offered_ns) / 1e6)
                        samples["feed"].append((fed - start) / 1e6)
                        samples["journal_append"].append((committed - fed) / 1e6)
                        samples["scheduled_to_commit"].append((committed - scheduled_ns) / 1e6)
                        seq += 1
                    result.update(processed=seq, effects=dict(Counter(row["kind"] for row in
                                                                      replay.trace)),
                                  positions=replay.positions, orders=len(replay.orders),
                                  journal_rows=db.execute(
                                      "SELECT count(*) FROM paper_event_v1").fetchone()[0])
                finally:
                    journal.release(writer)
        except Exception as error:
            errors.append(repr(error))
            ready.set()

    worker = threading.Thread(target=consume, daemon=True)
    worker.start()
    ready.wait()
    if errors:
        raise RuntimeError(errors[0])
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    dropped = 0
    for index, event in enumerate(events):
        scheduled = wall_start + (index * 1_000_000_000 // rate if rate else 0)
        delay = (scheduled - time.perf_counter_ns()) / 1e9
        if delay > 0:
            time.sleep(delay)
        offered = time.perf_counter_ns()
        try:
            queue.put_nowait((event, scheduled, offered))
            max_depth = max(max_depth, queue.qsize())
        except Full:
            dropped += 1
    # A dead worker cannot drain a full queue. Avoid a blocking sentinel in that case.
    while worker.is_alive():
        try:
            queue.put(sentinel, timeout=0.1)
            break
        except Full:
            continue
    worker.join()
    wall = (time.perf_counter_ns() - wall_start) / 1e9
    cpu = (time.process_time_ns() - cpu_start) / 1e9
    if errors:
        raise RuntimeError(errors[0])
    if result["processed"] + dropped != len(events) or result["journal_rows"] != result["processed"]:
        raise RuntimeError("event accounting or journal readback mismatch")
    return {"rate_per_second": rate or "burst", "offered": len(events), "dropped": dropped,
            "queue_capacity": capacity, "observed_max_queue_depth": max_depth,
            "wall_seconds": round(wall, 4), "process_cpu_seconds": round(cpu, 4),
            "process_cpu_one_core_percent": round(cpu / wall * 100, 2),
            "latency_ms_nearest_rank": {key: percentiles(values) for key, values in samples.items()},
            **result}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--events", type=int, default=300)
    parser.add_argument("--capacity", type=int, default=64)
    parser.add_argument("--rates", type=int, nargs="+", default=[100, 500])
    args = parser.parse_args()
    if not 2 <= args.events <= 5000 or not 1 <= args.capacity <= 5000:
        parser.error("events must be 2..5000 and capacity must be 1..5000")
    if any(rate <= 0 or rate > 100_000 for rate in args.rates):
        parser.error("rates must be 1..100000; burst is always included")
    artifact = compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")
    profile = profile_data(json.loads((EXAMPLES / "tw-fixture-v1.json").read_bytes()))
    capability = check_target(artifact, profile)
    if capability["diagnostics"]:
        raise RuntimeError(str(capability["diagnostics"]))
    scenario = json.loads((EXAMPLES / "tw-oco-exit.json").read_bytes())
    scenario.pop("expected", None)
    start = datetime.fromisoformat("2026-12-08T09:00:00+08:00")
    scenario["events"] = [
        {"id": f"q{i}", "kind": "quote", "at": (start + timedelta(milliseconds=i)).isoformat(),
         "symbol": "DEMO_A", "price": "105", "quantity_shares": 1000,
         "match_kind": "regular_trade"} for i in range(args.events)
    ]
    scenario = scenario_data(scenario, profile)
    args.scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="offline-replay-", dir=args.scratch) as tmp:
        cases = [run_case(artifact, profile, scenario, Path(tmp) / f"{index}.sqlite", rate,
                          args.capacity) for index, rate in enumerate([*args.rates, 0])]
    print(json.dumps({"fixture": "tw-oco-deck / tw-fixture-v1 / synthetic 105 TWD quotes",
                      "broker_mutations_reported_by_offline_contract": 0, "cases": cases,
                      "limitations": [
                          "Queue and scheduling belong to this benchmark, not the product.",
                          "Only accepted events have latency samples; drops are excluded.",
                          "Offer lateness includes scheduler/GIL delays; burst has one deadline.",
                          "Feed and append are timed separately; append includes SQLite commit, "
                          "not physical-media durability proof.",
                          "Setup, validation and teardown are excluded; no network or broker stages.",
                          "Broker mutations are an offline contract, not independently instrumented.",
                          "One card locks after first trigger; later events exercise a lighter path.",
                          "Queue depth is sampled after insertion and may miss transient peaks.",
                      ]}, indent=2))


if __name__ == "__main__":
    main()
