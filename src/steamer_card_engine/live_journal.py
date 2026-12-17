"""Private durable intent log. A process crash leaves a blocking open attempt."""

from contextlib import closing, contextmanager
from datetime import date
import json
from pathlib import Path
import sqlite3

from .live_plan import Blocked, Plan, canonical, digest, taipei
from .workshop_v3_store import ServiceLock

BASE = Path(__file__).resolve().parents[2] / ".state" / "live-acceptance"
ACTIONS = ("buy", "change", "cancel_buy", "sell", "cancel_sell")


@contextmanager
def ledger(base=BASE, *, exclusive=False):
    base.mkdir(parents=True, exist_ok=True)
    if exclusive:
        with ServiceLock(base), ledger(base) as db:
            yield db
        return
    with closing(sqlite3.connect(base / "intents.sqlite", timeout=2)) as db:
        db.execute("PRAGMA synchronous=FULL")
        yield Journal(db)


class Journal:
    """One attempt owns the only exposure. All writes commit before returning."""

    def __init__(self, db):
        self.db = db
        with db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS attempts(
                    run TEXT PRIMARY KEY, station TEXT NOT NULL, day TEXT NOT NULL,
                    account TEXT NOT NULL, plan TEXT NOT NULL, version TEXT NOT NULL,
                    cost INTEGER NOT NULL, turnover INTEGER NOT NULL,
                    closed INTEGER NOT NULL DEFAULT 0, proof TEXT NOT NULL DEFAULT ''
                );
                CREATE UNIQUE INDEX IF NOT EXISTS sole_owner ON attempts(closed) WHERE closed=0;
                CREATE TABLE IF NOT EXISTS entries(
                    run TEXT NOT NULL, action TEXT NOT NULL, at TEXT NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(run,action)
                );
            """)

    def outstanding(self):
        row = self.db.execute("SELECT run,day,account,plan FROM attempts WHERE closed=0").fetchone()
        if row:
            return row[0], row[2], Plan.restore(json.loads(row[3]), date.fromisoformat(row[1]))
        return None

    def totals(self, station, day):
        n, cost, amount = self.db.execute(
            "SELECT count(*),coalesce(sum(cost),0),coalesce(sum(turnover),0) FROM attempts "
            "WHERE station=? AND day=? AND NOT EXISTS (SELECT 1 FROM entries "
            "WHERE entries.run=attempts.run AND entries.action='buy.not_called')",
            (station, day.isoformat()),
        ).fetchone()
        return dict(attempts=n, cost=cost, turnover=amount)

    def proofs(self, version):
        return {
            case: run
            for run, case in self.db.execute(
                "SELECT run,proof FROM attempts WHERE station='test' AND version=? "
                "AND closed=1 AND proof!='' ORDER BY rowid",
                (version,),
            )
        }

    def retired(self, account, day, symbol=None):
        records = {}
        for row, plan in self.db.execute(
            "SELECT e.body,a.plan FROM entries e JOIN attempts a ON e.run=a.run "
            "WHERE a.account=? AND a.day=? AND a.closed=1 AND e.action IN ('flat','recovered')",
            (account, day.isoformat()),
        ):
            if symbol is None or json.loads(plan)["symbol"] == symbol:
                records.update(json.loads(row)["receipts"])
        return records

    def _append(self, run, action, body):
        if not self.db.execute(
            "SELECT 1 FROM attempts WHERE run=? AND closed=0", (run,)
        ).fetchone():
            raise Blocked("找不到這輪未結案的操作權。")
        self.db.execute(
            "INSERT INTO entries VALUES (?,?,?,?)",
            (run, action, taipei().isoformat(), canonical(body)),
        )

    def begin(self, run, plan, account, version, high, intent):
        # The daily debit, active lock and first immutable intent are indivisible.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.outstanding():
                raise Blocked("上次可能仍有委託或部位。請先唯讀查核。")
            reasons = plan.barriers(self.totals(plan.station, plan.day), high)
            if reasons:
                raise Blocked("".join(reasons))
            est = plan.estimate(high)
            self.db.execute(
                "INSERT INTO attempts(run,station,day,account,plan,version,cost,turnover) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    run,
                    plan.station,
                    plan.day.isoformat(),
                    account,
                    canonical(plan.data()),
                    version,
                    est["reserve"],
                    est["notional"],
                ),
            )
            self._append(run, "buy", intent)

    def intent(self, run, action, **body):
        if action not in ACTIONS[1:]:
            raise Blocked("操作不在本批授權清單內。")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            entries = self.entries(run)
            if "buy.ack" not in entries or action in entries:
                raise Blocked("操作重複或缺少前置確認，禁止重送。")
            if action == "sell" and (
                "buy.fill" not in entries or body.get("winner") not in ("stop", "timeout", "profit")
            ):
                raise Blocked("缺少本輪成交或出場勝方。")
            if action == "cancel_sell" and "sell.ack" not in entries:
                raise Blocked("尚未確認出場單。")
            self._append(run, action, body)

    def record(self, run, key, **body):
        if key in ACTIONS:
            raise Blocked("意圖必須先檢查額度與操作權。")
        with self.db:
            self._append(run, key, body)

    def entries(self, run):
        return {
            k: json.loads(v)
            for k, v in self.db.execute(
                "SELECT action,body FROM entries WHERE run=? ORDER BY rowid", (run,)
            )
        }

    def not_called(self, run, action):
        """Only when the in-process final veto fired before entering the SDK call."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            entries = self.entries(run)
            if action not in entries or action + ".ack" in entries:
                raise Blocked("無法確定未送出，保留原意圖。")
            self._append(run, action + ".not_called", {})
            if action == "buy" and set(entries) == {"buy"}:
                self.db.execute(
                    "UPDATE attempts SET cost=0,turnover=0,closed=1 WHERE run=? AND closed=0",
                    (run,),
                )

    def settle(self, run, *, cost, turnover, receipts, recovery=False):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            entries = self.entries(run)
            if any(
                k in entries and k + ".ack" not in entries and k + ".not_called" not in entries
                for k in ACTIONS
            ):
                raise Blocked("尚有未知操作，保留額度，請人工接手。")
            if "buy.fill" in entries:
                if "sell.fill" not in entries or (
                    "cancel_sell" in entries and "cancel_sell.not_called" not in entries
                ):
                    raise Blocked("仍有部位或賣出結果不明，請人工接手。")
            elif "cancel_buy.ack" not in entries or "sell" in entries:
                raise Blocked("買單尚未核銷，不得釋放保留。")
            if not receipts or set(receipts) != {
                entries[k]["identity"] for k in ("buy.ack", "sell.ack") if k in entries
            }:
                raise Blocked("期末查詢未能覆蓋所有本輪委託。")
            self._append(
                run,
                "recovered" if recovery else "flat",
                {"cost": cost, "turnover": turnover, "receipts": receipts},
            )
            self.db.execute(
                "UPDATE attempts SET cost=?,turnover=?,closed=1 WHERE run=? AND closed=0",
                (cost, turnover, run),
            )

    def qualify(self, run, version, case):
        # Called only by the actual isolated test worker after report sealing.
        with self.db:
            entries = self.entries(run)
            proof = ("change.ack", "cancel_buy.ack") if case == "A" else ("buy.fill", "sell.fill")
            if "flat" not in entries or not all(key in entries for key in proof):
                raise Blocked("沒有完整的測試站收尾證據。")
            cur = self.db.execute(
                "UPDATE attempts SET proof=? WHERE run=? AND station='test' AND version=? "
                "AND closed=1 AND proof='' AND json_extract(plan,'$.case')=?",
                (case, run, version, case),
            )
            if cur.rowcount != 1:
                raise Blocked("測試站成績與批次不符。")


def account_key(station, account, broker):
    return digest(["TWSE", station, account, broker])


def order_key(account, order):
    return digest([account, order])
