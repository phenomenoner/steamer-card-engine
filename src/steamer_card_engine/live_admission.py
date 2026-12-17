"""Operator-only, one-use previews. A preview never grants broker authority."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import re
import secrets
import time

from .acceptance_report import fingerprints, read
from .live_journal import BASE, ledger
from .live_plan import (
    BOOK_DAY,
    Blocked,
    LAST_ENTRY,
    Plan,
    START,
    STATIONS,
    TZ,
    canonical,
    day_preset,
    digest,
    taipei,
)
from .live_rehearsal import rehearse

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "frontend/src-tauri/target/release/steamer-desktop.exe"
PREVIEW_TTL = 180
SUPERVISED_FILE = "supervised-20261211.json"

# The mandatory offline and recovery cases participate in admission. Pin their
# local execution dependencies and fixtures as well as the live worker itself.
PREFLIGHT_MODULES = (
    "card_program deck_composition feature_cards odd_lot_replay offline_replay "
    "offline_session paper_authority selection_alert smart_catalog smart_replay "
    "superpy_contract superpy_sim taiwan_market timed_cards workshop_account "
    "workshop_condition_paper workshop_market workshop_ownership workshop_plan "
    "workshop_replay workshop_sources workshop_v3_activity workshop_v3_auth "
    "workshop_v3_ledger workshop_v3_plan workshop_v3_runtime workshop_v3_store"
).split()


def current_version():
    # Bind proof to the adapter, native confirmation, UI executable and loaded SDK.
    src = Path(__file__).resolve().parent
    files = [
        *src.glob("live_*.py"),
        *src.glob("acceptance_*.py"),
        *(src / (name + ".py") for name in PREFLIGHT_MODULES),
        src / "workshop_catalog.json",
        ROOT / "examples/offline/tw-paper-authority.json",
        src / "workshop_v3_api.py",
        src / "dashboard/api.py",
        ROOT / "tools/start_acceptance.py",
        ROOT / ".venv/Scripts/python.exe",
        DESKTOP,
    ]
    dist_root = ROOT / "frontend/dist"
    if not (dist_root / "index.html").is_file():
        raise Blocked("缺少桌面介面，請重建後再預檢。")
    files.extend(
        f for f in dist_root.rglob("*") if f.is_file() and f.suffix in {".html", ".js", ".css"}
    )
    dist = metadata.distribution("kgisuperpy")
    if dist.version != "2.1.4":
        raise Blocked("本版只允許 SuperPy 2.1.4。")
    sdk = Path(dist.locate_file("kgisuperpy"))
    files.extend(
        f for f in sdk.rglob("*") if f.is_file() and f.suffix.lower() in {".py", ".pyd", ".dll"}
    )
    return digest([(str(f.resolve()), sha256(f.read_bytes()).hexdigest()) for f in sorted(files)])


def desktop_enabled():
    return (
        os.environ.get("STEAMER_ACCEPTANCE_LOGIN") == "1"
        and os.environ.get("STEAMER_ACCEPTANCE_DESKTOP") == "1"
        and DESKTOP.is_file()
    )


def review_approved(version, plan=None):
    """Read-only local receipt, written offline only after validating the sealed wave.

    The installation and its local owner are trusted. This detects evidence drift,
    not an administrator replacing every local file. Never take paths from HTTP.
    """
    try:
        doc = json.loads((BASE / "production-review.json").read_text("utf8"))
        if doc["version"] != version or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}", doc["batch"]):
            return False
        folder = ROOT / "runs" / doc["batch"] / "review"

        def verified(name, expected):
            raw = (folder / (name + ".json")).read_bytes()
            if sha256(raw).hexdigest() != expected:
                raise ValueError("審查紀錄已變更。")
            return json.loads(raw)

        wave = verified("wave", doc["wave"])
        outcome = verified("synthesis", doc["synthesis"])
        candidate = verified("candidate", wave["candidateManifest"]["sha256"])
        for key, name in (
            ("evidenceIndex", "evidence"),
            ("reviewPlan", "plan"),
            ("coverageMatrix", "matrix"),
        ):
            verified(name, wave[key]["sha256"])
        (lane,) = outcome["laneReports"]
        (auditor,) = outcome["auditReports"]
        primary = verified("primary", lane["sha256"])
        audit = verified("audit", auditor["sha256"])
        # The supervised 12/18 clearance cannot authorize a manual order, a
        # different day, another ticker, or a higher price. The profile stamp
        # is in the candidate reviewed by both lanes, not a browser option.
        approved = candidate.get("approvalProfile")
        if (
            not approved
            or plan is None
            or approved != plan.profile_stamp()
            or approved != doc.get("profile")
        ):
            return False
        return (
            candidate["version"] == version
            and outcome["topology"] == "SINGLE_PLUS_NARROW_AUDITOR"
            and outcome["actualCandidateVerdict"] == primary["actualCandidateVerdict"] == "PASS"
            and outcome["findingSetStatus"] == "AUDITED_BATCH_COMPLETE"
            and primary["findingSetStatus"] == "BATCH_COMPLETE"
            and outcome["unresolvedChallengeIds"] == audit["unresolvedChallengeIds"] == []
            and wave["reviewWaveId"]
            == outcome["reviewWaveId"]
            == primary["binding"]["reviewWaveId"]
            == audit["binding"]["reviewWaveId"]
            and primary["binding"]["candidateManifestSha256"] == wave["candidateManifest"]["sha256"]
            and audit["binding"]["peerReportSha256"] == lane["sha256"]
            and audit["auditor"]["id"] != primary["reviewer"]["id"]
            and audit["auditMode"] == "NARROW"
            and audit["recommendation"] == "READY_FOR_SYNTHESIS"
        )
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return False


def production_admitted(version, plan):
    """Owner permission for the dated preflight is separate from both review and order consent.

    The trusted local operator installs a fixed, version-bound record offline.
    No form, URL, environment variable or API response can create or select it.
    Revocation must continue to work even when a favorable review exists.
    """
    if plan.station != "production":
        return False
    if plan.day != BOOK_DAY:
        return review_approved(version, plan)
    if plan.expiry != "book" or not re.fullmatch(r"[a-f0-9]{64}", version):
        return False
    try:
        profile = Plan.parse(day_preset(BOOK_DAY), BOOK_DAY)
        if plan.profile_stamp() != profile.stamp:
            return False
        path = BASE / SUPERVISED_FILE
        expected = canonical(
            dict(
                purpose="supervised-preflight-v1",
                day=BOOK_DAY.isoformat(),
                version=version,
                profile=profile.stamp,
                station="production",
                symbol="6116",
                case="B",
                attempts=1,
            )
        ).encode("ascii")
        return not path.is_symlink() and path.read_bytes() == expected
    except (OSError, Blocked, ValueError, TypeError, ArithmeticError):
        return False


def qualified(db, version, folder):
    result = []
    for case, run in db.proofs(version).items():
        try:
            path = folder / run
            manifest = read(path, "manifest.json")
            row = read(path, "result.json")
            if (
                manifest.get("run_id") == run
                and manifest.get("mode") == "trade"
                and manifest.get("environment") == "test"
                and manifest.get("version") == version
                and manifest.get("trade_enabled") is True
                and row.get("status") == "pass"
                and row.get("trade", {}).get("case") == case
                and row.get("trade", {}).get("safe") is True
                and fingerprints(path) == read(path, "sha256.json")
            ):
                result.append(case)
        except (OSError, ValueError, AttributeError):
            continue
    return sorted(result)


def restrictions(plan, db, folder, version, now):
    reasons = plan.barriers(db.totals(plan.station, plan.day))
    if db.outstanding():
        reasons.append("有上次未結案的意圖，請先唯讀查核。")
    if plan.station == "production" and not production_admitted(version, plan):
        reasons.append(
            "公開測試版沒有生效中的正式站預設，請使用離線驗收。"
            if plan.day == BOOK_DAY
            else "這個版本與設定尚無完整的獨立審查通過紀錄。正式站僅開放已核對的當日預設。"
        )
    try:
        plan.check_clock(now)
    except Blocked as exc:
        reasons.append(str(exc))
    return reasons


@dataclass(frozen=True)
class Preview:
    plan: Plan
    token: str
    expires: float
    version: str

    def consume(self, data, now):
        if (
            set(data) != {"token"}
            or not isinstance(data["token"], str)
            or not secrets.compare_digest(data["token"], self.token)
            or now.date() != self.plan.day
            or time.monotonic() >= self.expires
        ):
            raise Blocked("預覽無效或已過期，請重新演練。")
        if not desktop_enabled() or current_version() != self.version:
            raise Blocked("桌面或程式版本已變動，請重新啟動。")
        return self.plan


def preview(data, folder):
    now = taipei()
    plan = Plan.parse(data, now.date())
    estimates = plan.estimate()
    trials = [] if plan.barriers(dict(attempts=0, cost=0, turnover=0)) else rehearse(plan)
    active = None
    if desktop_enabled():
        version = current_version()
        with ledger() as db:
            totals = db.totals(plan.station, plan.day)
            blocked = restrictions(plan, db, folder, version, now)
            # Station reports are informational, never production admission.
            passed = qualified(db, version, folder) if plan.station == "test" else []
        if not blocked and trials:
            active = Preview(plan, secrets.token_hex(24), time.monotonic() + PREVIEW_TTL, version)
    else:
        totals = dict(attempts=0, cost=0, turnover=0)
        blocked = ["連線驗收請使用本機 Tauri 專用工作台。", *plan.barriers(totals)]
        passed = []
    return active, dict(
        plan=plan.data(),
        day=plan.day.isoformat(),
        station=STATIONS[plan.station],
        totals=totals,
        estimates=estimates,
        rehearsal=trials,
        blocked=blocked,
        qualified=passed,
        token=active.token if active else None,
        expires=PREVIEW_TTL,
    )


def summary():
    enabled = desktop_enabled()
    now = taipei()
    today = now.date()
    result = dict(desktop=enabled, today=today.isoformat(), pending=None)
    day = today
    if now.time() >= LAST_ENTRY and day_preset(today + timedelta(days=1)):
        day += timedelta(days=1)
    profile = None
    if enabled and (preset := day_preset(day)):
        profile = Plan.parse(preset, day)
        result["preset" if day == today else "upcoming"] = preset
        result["presetEstimate"] = profile.estimate()
        start = datetime.combine(day, START, TZ)
        end = datetime.combine(day, LAST_ENTRY, TZ)
        boundary = start if now < start else end if now < end else None
        result["window"] = dict(
            day=day.isoformat(),
            phase="before" if now < start else "open" if now < end else "ended",
            refreshIn=max(1, int((boundary - now).total_seconds()) + 1) if boundary else None,
            admitted=False,
            reviewed=False,
            supervised=day == BOOK_DAY,
        )
        try:
            if (BASE / "production-review.json").is_file() or (BASE / SUPERVISED_FILE).is_file():
                version = current_version()
                result["window"]["admitted"] = production_admitted(version, profile)
                result["window"]["reviewed"] = review_approved(version, profile)
        except (OSError, Blocked, ValueError, RuntimeError):
            result["blocked"] = "版本檢查未完成，請重新啟動已驗證的工作台。"
    if enabled and (BASE / "intents.sqlite").exists():
        try:
            with ledger() as db:
                if profile:
                    result["window"]["used"] = db.totals("production", day)["attempts"]
                open_run = db.outstanding()
                if open_run:
                    run, _, plan = open_run
                    result["pending"] = dict(
                        run=run,
                        station=STATIONS[plan.station],
                        symbol=plan.symbol,
                        day=plan.day.isoformat(),
                    )
        except Exception:
            result["blocked"] = "無法讀取實單帳本。請先在券商端查明餘單及部位。"
    return result
