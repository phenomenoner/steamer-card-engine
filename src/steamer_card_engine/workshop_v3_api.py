"""The loopback-only v3 author, operator and simulated execution boundary."""

from collections import deque
from contextlib import contextmanager
from copy import deepcopy
import os
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic, time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import smart_catalog, superpy_contract as broker, superpy_sim
from .card_program import ProgramError, choice, digest, identifier, integer, table
from .deck_composition import decode_composition
from .workshop_api import configured_paths
from .workshop_sources import SOURCES, dataset_for
from .workshop_plan import compile_graph, number
from .workshop_v3_auth import MAX_BODY_BYTES, LocalAuthority
from .workshop_v3_plan import PROFILE_SCHEMA, builtin_decks, card_catalog, compile_batch, compile_flow, normalize_profile

PREFIX = "/api/offline/workshop/v3"
DESKTOP_ORIGINS = ("http://tauri.localhost", "https://tauri.localhost", "tauri://localhost")
router = APIRouter(prefix=PREFIX)
PAPER_ACTIONS = ("cancel_order", "amend_order", "allocate_position")
PAPER_FIELDS = "order_id price instance symbol lots from_instance"
CALENDAR_SOURCES = {"calendar-open": "晚到與修訂合成案例", "calendar-closed": "休市日合成案例"}


def _error(code, path, message):
    return ProgramError(code, path, message)


def _read_dataset(source):
    if isinstance(source,str) and source in broker.SOURCES:
        return superpy_sim.dataset(source)
    if source == smart_catalog.SOURCE:
        from .smart_replay import dataset
        return dataset()
    choice(source, "source", *SOURCES, *CALENDAR_SOURCES)
    if source in CALENDAR_SOURCES:
        from .workshop_v3_data import calendar_dataset

        return calendar_dataset(source)
    paths = configured_paths(source)
    if paths is None:
        raise _error("SOURCE_UNAVAILABLE", "source", "本機尚未設定或已移除這份錄檔。")
    try:
        return dataset_for(source, {}, paths)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise _error("INVALID_CAPTURE", "source", "無法核對本機模擬來源。") from error


def _exercise_dataset(graph, *, adapter=False):
    if adapter:
        return _read_dataset(broker.SMART if smart_catalog.requires_smart(graph) else broker.BASIC)
    return _read_dataset(smart_catalog.SOURCE if smart_catalog.requires_smart(graph) else "synthetic")


def broker_summary(graph):
    try:
        from .workshop_scenarios import supports_cases
        plan = compile_flow(graph)["plan"]
        return {"supported": True, "branch_verification": supports_cases(plan), **broker.inspect_plan(plan)}
    except ProgramError as exc:
        return {"supported":False,"reason":exc.message,"diagnostic":exc.diagnostic()}


def _source_view(dataset):
    shared = dataset.info() | {"subscriptionLimit": dataset.subscription_limit}
    if dataset.origin != "synthetic":
        shared["blueprints"] = list(SOURCES[dataset.source][1])
    return shared


class WorkshopService:
    """One owned data directory and the paper-only v3 business operations."""

    def __init__(self, store, authority, *, v4_enabled=False):
        self.store = store
        self.authority = authority
        self.access_audit = deque(maxlen=200)
        self.start_gate = Lock()
        self.exercise_slot = BoundedSemaphore(1)
        self.clock_gate = Lock()
        self.host_sample = (monotonic(), time())
        self.closing = False
        self.v4_enabled = v4_enabled

    def observe_host(self):
        """Gate state changes after the host clock halts or diverges during sleep."""
        with self.clock_gate:
            tick, wall = monotonic(), time()
            prior_tick, prior_wall = self.host_sample
            elapsed, wall_elapsed = tick - prior_tick, wall - prior_wall
            if elapsed > 10 or abs(wall_elapsed - elapsed) > 5:
                self.store.mark_interrupted("host_clock_gap")
            self.host_sample = (tick, wall)

    def seed_catalog(self):
        for graph in builtin_decks():
            if self.store.read_deck(graph["id"], graph["version"]) is None:
                evidence = self.exercise(graph, include_result=smart_catalog.requires_smart(graph))
                self.store.publish(graph, {**evidence, "provenance": "bundled"})

    def exercise(self, graph, *, include_result=False, adapter=False):
        if not self.exercise_slot.acquire(blocking=False):
            raise _error("ACTIVE_EXERCISE", "deck", "本機已有隔離演練，請稍後再次提交。")
        try:
            return self._exercise(graph, include_result=include_result,adapter=adapter) if include_result or adapter else self._exercise(graph)
        finally:
            self.exercise_slot.release()

    def _exercise(self, graph, *, include_result=False, adapter=False):
        dataset = _exercise_dataset(graph, adapter=adapter)
        return WorkshopService.run_fixture(graph, dataset, include_result=include_result, adapter=adapter)

    @staticmethod
    def run_fixture(graph, dataset, *, include_result=False, adapter=False, observations=False):
        from .workshop_v3_runtime import advance_simulation, new_simulation

        flow = compile_flow(graph)
        profile = {"schema": PROFILE_SCHEMA, "id": "author-fixture", "name": "隔離演練", "source": dataset.source,
                   "account_mode": "independent", "sharing": False,
                   "instances": [{"id": "fixture", "deck_id": graph["id"], "deck_version": graph["version"]}]}
        plan = compile_batch(profile, lambda deck_id, version: graph, _source_view(dataset))
        state = new_simulation(plan, dataset)
        state = advance_simulation(plan, dataset, state, limit=min(64, len(dataset.frames) + 16))
        nodes = state["instances"]["fixture"]["nodes"]
        failed_codes = {"COMPUTE_TIMEOUT", "COMPUTE_CAPACITY", "INVENTORY_SEED_FAILED", "UNSUPPORTED_CARD"}
        if (any(node["state"] in {"error", "failed", "unsupported"} for node in nodes.values()) or
                any(item["code"] in failed_codes for item in state["diagnostics"])):
            raise _error("FIXTURE_FAILED", "deck", "組合演練有卡牌錯誤，請先核對接點及條件。")
        evidence = {"mode": "isolated_fixture", "validated": True, "source_hash": dataset.source_hash,
                    "date": dataset.date, "flow_id": flow["flow_id"], "frames": state["cursor"],
                    "effects": sorted({card["effect"] for card in flow["plan"]["cards"]}),
                    "nodes": {node: result["state"] for node, result in nodes.items()}}
        if adapter:
            evidence["broker"]={**plan["members"][0]["broker"],**superpy_sim.evidence(state["ledger"])}
            evidence["broker"]["unreached"]=[nid for nid in evidence["broker"]["order_nodes"]
                if not (nodes[nid].get("order_id") or nodes[nid].get("orders"))]
            if state["status"]!="completed" or any(d["code"] not in ("EXPIRED_SNAPSHOT","EMPTY_POOL") for d in state["diagnostics"]):
                raise _error("SUPERPY_SIMULATION_FAILED","deck","模擬有未核對的回報或委託失敗，請核對參數與資金部位。")
        if include_result:
            from .workshop_verify import member_result

            evidence["result"] = member_result(state, "fixture", flow["plan"] if observations else None)
        return evidence

    @contextmanager
    def verification_slot(self):
        if not self.exercise_slot.acquire(blocking=False):
            raise _error("ACTIVE_EXERCISE", "deck", "本機已有隔離演練，請稍後再次提交。")
        try:
            yield
        finally:
            self.exercise_slot.release()

    def verify(self, compiled):
        from .workshop_verify import verify

        with self.verification_slot():
            return verify(compiled)

    def verify_batch(self, data):
        from .workshop_batch_verify import verify_batch

        request = table(data, "verify", "profile_id revision preview_id", "test_document")
        packet = None
        if "test_document" in request:
            if not isinstance(request["test_document"], str):
                raise _error("INVALID_PROBES", "test_document", "請選擇驗證輸入 JSON 檔。")
            packet = decode_composition(request["test_document"].encode("utf-8"))
            if not isinstance(packet, dict):
                raise _error("INVALID_PROBES", "test_document", "請提供驗證輸入物件。")
        with self.verification_slot():
            preview, _, _ = self.preview(request["profile_id"], request["revision"])
            if preview["preview_id"] != request["preview_id"]:
                raise _error("STALE_PREVIEW", "preview_id", "預檢內容已改變，請重新預檢。")
            if preview["carryover"]["required"] or preview["carryover"].get("outstanding"):
                raise _error("CARRYOVER_REQUIRED", "profile_id", "此批仍有承接部位或在途單。請另存新批次後驗證。")
            plan = preview["plan"]
            result = verify_batch(plan["profile"], self.store.read_deck,
                                  expected=plan["batch_plan_id"], packet=packet)
            return {**result, "preview_id": request["preview_id"], "revision": request["revision"]}

    def catalog(self):
        decks=self.store.list_decks()
        for row in decks:
            row["broker"]=broker_summary(row["deck"])
        return {"broker":broker.describe(),"cards": card_catalog(), "decks": decks, "sources": [
            {"id": key, "title": source[0], "available": configured_paths(key) is not None,
             "mode": "synthetic" if key == "synthetic" else "recorded"} for key, source in SOURCES.items()] + [
            {"id": key, "title": title, "available": True, "mode": "synthetic"}
            for key, title in {**CALENDAR_SOURCES, smart_catalog.SOURCE: smart_catalog.SOURCE_TITLE, **broker.SOURCES}.items()]}

    def author_operation(self, operation, data, work_id=None):
        if self.v4_enabled and operation in ("propose", "archive"):
            raise _error("UPGRADE_AUTHOR_CLI", "authorization", "請用第四代作者工具，經操作者核准後寫入。")
        stage = {"compile": "compiling", "dry_run": "testing", "propose": "testing", "archive": "archiving"}[operation]
        journal = self.store.activity
        linked = work_id is not None
        if linked:
            identifier(work_id, "work_id")
            journal.change(work_id, ("drafting",), stage)
        else:
            name = (data.get("name") or data.get("deck_id")) if isinstance(data, dict) else None
            title = name if isinstance(name, str) and name.strip() and name.strip().isprintable() else "組合版本"
            work_id = journal.begin(title.strip()[:80], stage)["id"]
        try:
            if operation == "archive":
                doc = table(data, "archive", "deck_id deck_version archived")
                key = identifier(doc["deck_id"], "deck_id")
                version = integer(doc["deck_version"], "deck_version", 1, 2**53 - 1)
                if not isinstance(doc["archived"], bool):
                    raise _error("EXPECTED_BOOLEAN", "archived", "請明確指定封存或恢復。")
                status = self.store.set_archived(key, version, doc["archived"], work_id=work_id)
                return {"deck_id": key, "deck_version": version, "status": status}
            result = compile_flow(data)
            result["broker"]=broker.inspect_plan(result["plan"])
            if operation!="compile":
                result=self.exercise(data,include_result=True,adapter=True)
            if operation == "propose":
                journal.change(work_id, (stage,), "publishing")
                return self.store.publish(data, result, work_id=work_id)
            outcome = "compiled" if operation == "compile" else "tested"
            journal.change(work_id, (stage,), "drafting" if linked else outcome, detail=outcome)
            return result
        except Exception as error:
            journal.change(work_id, (stage, "publishing"), "failed",
                           detail=error.code if isinstance(error, ProgramError) else "WORK_FAILED")
            raise

    def put_profile(self, path_id, payload):
        record = table(payload, "request", "profile expected_revision")
        profile = normalize_profile(record["profile"])
        if profile["id"] != path_id:
            raise _error("PROFILE_ID_MISMATCH", "profile.id", "設定識別與網址不一致。")
        expected = record["expected_revision"]
        if expected is not None:
            integer(expected, "expected_revision", 0, 2**53 - 1)
        return self.store.put_profile(profile, expected)

    def preview(self, profile_id, revision):
        self.observe_host()
        identifier(profile_id, "profile_id")
        integer(revision, "revision", 1, 2**53 - 1)
        record = self.store.get_profile(profile_id)
        if record is None:
            raise _error("UNKNOWN_PROFILE", "profile_id", "沒有這個已保存設定。")
        if record["revision"] != revision:
            raise _error("STALE_PROFILE", "revision", "設定已更新，請讀回後重新預檢。")
        profile = record["profile"]
        dataset = _read_dataset(profile["source"])
        plan = compile_batch(profile, self.store.read_deck, _source_view(dataset))
        if profile["allocations"]:
            from .workshop_v3_ledger import create_ledger, seed_positions

            positions = next((event["positions"] for event in dataset.frames if "positions" in event), [])
            if "broker" in plan:
                positions=superpy_sim.inventory(next((e["InventorySum"] for e in dataset.frames if "InventorySum" in e),[]))
            try:
                ledger = create_ledger("shared", [item["id"] for item in profile["instances"]], dataset.opening_cash)
                seed_positions(ledger, list(positions), profile["allocations"])
            except (ValueError, ProgramError) as error:
                raise _error("POSITION_ALLOCATION_REJECTED", "profile.allocations", str(error)) from error
        prior = self.store.latest_run(profile_id)
        carryover = self._carryover_view(prior)
        occupied = self.store.active_run_summary()
        block = None
        if carryover["required"]:
            try:
                self._check_carryover_scope(plan, prior, carryover)
            except ProgramError as error:
                block = error.diagnostic()
        preview_id = digest([profile_id, revision, plan["batch_plan_id"], carryover, occupied, block])
        return {"plan": plan, "preview_id": preview_id, "carryover": carryover,
                "occupied": occupied, "carryover_block": block}, dataset, prior

    def start(self, payload):
        from .workshop_v3_runtime import new_simulation

        request = table(payload, "start", "profile_id revision preview_id request_id", "accept_carryover")
        request_id = identifier(request["request_id"], "request_id")
        accept = request.get("accept_carryover", False)
        if not isinstance(accept, bool):
            raise _error("EXPECTED_BOOLEAN", "accept_carryover", "既有部位是否承接須明確確認。")
        binding = {key: request[key] for key in ("profile_id", "revision", "preview_id")} | {"accept_carryover": accept}
        prior = self.store.get_started(request_id)
        if prior is not None:
            if prior["binding"] != binding:
                raise _error("REQUEST_CONFLICT", "request_id", "這個啟動識別已用於其他設定。")
            return prior["run"]
        result, dataset, predecessor = self.preview(request["profile_id"], request["revision"])
        if result["preview_id"] != request["preview_id"]:
            raise _error("STALE_PREVIEW", "preview_id", "流程、來源或執行狀態已變更，請重新預檢。")
        if result["occupied"]:
            raise _error("ACTIVE_RUN", "profile_id", "已有活動批次，請先到執行監控核對。")
        plan = result["plan"] | {"execution_nonce": request_id}
        state = new_simulation(plan, dataset)
        self._carryover(plan, state, accept, predecessor, result["carryover"])
        pinned = (predecessor["id"], predecessor["revision"]) if predecessor else ()
        return self.store.start(request_id, binding, plan, state, request["revision"], expected_predecessor=pinned)

    @staticmethod
    def _carryover_view(prior):
        if prior is None:
            return {"required": False, "positions": []}
        state = prior["state"]
        positions = [{"account": key, **row} for key, account in state["ledger"]["accounts"].items()
                     for row in account["positions"] if row["lots"] > 0]
        outstanding = [key for key, order in state["ledger"]["orders"].items() if order["remaining_lots"]]
        return {"required": bool(positions), "positions": positions, "outstanding": outstanding,
                "prior_run_id": prior["id"], "prior_revision": prior["revision"], "status": state["status"]}

    @staticmethod
    def _check_carryover_scope(plan, prior, view):
        original = prior["plan"]["profile"]
        if ("broker" in plan or "broker" in prior["plan"]) and (
            original["source"]!=plan["profile"]["source"] or
            prior["plan"].get("broker",{}).get("revision")!=plan.get("broker",{}).get("revision")):
            raise _error("CARRYOVER_SCOPE_CHANGED","profile.source","模擬介面或資料來源已變，請另存副本使用獨立帳本。")
        holders = {row["instance"] for row in view["positions"] if row["instance"] is not None}
        members = {member["id"] for member in plan["profile"]["instances"]}
        if original["account_mode"] != plan["profile"]["account_mode"] or not holders <= members:
            raise _error("CARRYOVER_SCOPE_CHANGED", "profile.instances", "請保留持倉實例及帳戶模式，或先處置部位。")
        if plan["profile"]["allocations"] != original["allocations"]:
            raise _error("CARRYOVER_ALLOCATION_CONFLICT", "profile.allocations", "承接須沿用原分配；啟動後可明確移轉。")
        return members

    @staticmethod
    def _carryover(plan, state, accepted, prior, view):
        if prior is None:
            return
        if view["status"] not in {"completed", "stopped"} or view["outstanding"]:
            raise _error("ACTIVE_RUN", "profile_id", "前批尚在執行或仍有原單待核對。")
        if not view["required"]:
            return
        if not accepted:
            raise _error("CARRYOVER_REQUIRED", "accept_carryover", "上批仍有紙上部位，請先確認承接。")
        members = WorkshopService._check_carryover_scope(plan, prior, view)
        ledger = deepcopy(prior["state"]["ledger"])
        for instance in ledger["instances"]:
            if instance not in members and ledger["mode"] == "independent":
                # Historical orders retain their account identity; inactive members have no new graph nodes.
                ledger["accounts"][instance]["inactive"] = True
        ledger["instances"] = sorted(set(ledger["instances"]) | members)
        for key, account in state["ledger"]["accounts"].items():
            existing = ledger["accounts"].setdefault(key, account)
            existing.pop("inactive", None)
        ledger["audit"].append({"kind": "carryover", "prior_run_id": prior["id"], "prior_revision": prior["revision"]})
        state["ledger"] = ledger
        if "broker" in plan:
            superpy_sim.attach(ledger,plan["source"]["date"],ledger["superpy"]["symbols"])
        state["inventory_seeded"] = True
        state["intraday_symbols"] = list(prior["state"].get("intraday_symbols", []))

    def control(self, run_id, payload):
        from .workshop_v3_runtime import advance_simulation, control_simulation

        self.observe_host()
        command = table(payload, "command", "action expected_revision request_id", f"limit confirmation {PAPER_FIELDS}")
        action = command["action"]
        request_id = identifier(command["request_id"], "request_id")
        expected = integer(command["expected_revision"], "expected_revision", 1, 2**53 - 1)
        choice(action, "action", "advance", "pause", "resume", "stop", "hold_instance", "resume_instance",
               "reconcile", *PAPER_ACTIONS)
        instance, order = command.get("instance"), command.get("order_id")
        if instance is not None:
            identifier(instance, "instance")
        if order is not None:
            identifier(order, "order_id")
        count = integer(command.get("limit", 1), "limit", 1, 64)

        def update(run):
            if action in PAPER_ACTIONS:
                confirmation = self._paper_token(run, self._paper_command(command))
                if confirmation != command.get("confirmation"):
                    raise _error("PAPER_PREVIEW_REQUIRED", "confirmation", "請以最新帳本預覽並確認本次操作。")
                if action != "cancel_order":
                    self._paper_effect(run["state"], self._paper_command(command), "control-" + digest(request_id)[:28])
                    return run["state"]
            plan = run["plan"]
            data = None
            if action in {"advance", "resume"}:
                data = _read_dataset(plan["profile"]["source"])
                if data.source_hash != plan["source"]["sourceHash"]:
                    raise _error("SOURCE_CHANGED", "plan.source", "回放來源已變更，請保留原執行並核對來源。")
            if action == "advance":
                return advance_simulation(plan, data, run["state"], limit=count)
            return control_simulation(plan, data, run["state"], action, instance=instance, order_id=order)

        return self.store.change(run_id, request_id, expected, command, update)

    @staticmethod
    def _paper_command(document):
        action = choice(document["action"], "action", *PAPER_ACTIONS)
        if action == "allocate_position":
            owner = document.get("from_instance")
            return {"action": action, "instance": identifier(document.get("instance"), "instance"),
                    "symbol": identifier(document.get("symbol"), "symbol"),
                    "lots": integer(document.get("lots"), "lots", 1, 10000),
                    "from_instance": None if owner is None else identifier(owner, "from_instance")}
        order_id = identifier(document.get("order_id"), "order_id")
        if action == "cancel_order":
            return {"action": action, "order_id": order_id}
        raw = document.get("price")
        value = number(raw) if isinstance(raw, str) and len(raw) <= 32 else 0
        if value <= 0:
            raise _error("INVALID_PRICE", "price", "請使用正數紙上限價。")
        return {"action": action, "order_id": order_id, "price": str(value)}

    @staticmethod
    def _paper_token(run, operation):
        return digest([run["id"], run["revision"], operation])

    @staticmethod
    def _paper_effect(state, operation, receipt_id):
        from .workshop_v3_ledger import allocate
        from .superpy_sim import amend, cancel

        ledger = state["ledger"]
        at = state.get("at") or "paper-control"
        action = operation["action"]
        try:
            if action == "allocate_position":
                return allocate(ledger, operation["instance"], operation["symbol"], operation["lots"], receipt_id, at,
                                from_instance=operation["from_instance"])
            if action == "amend_order":
                return amend(ledger, operation["order_id"], receipt_id, operation["price"], at)
            return cancel(ledger, operation["order_id"], receipt_id, at)
        except ValueError as error:
            raise _error("PAPER_OPERATION_REJECTED", "action", str(error)) from error

    def preview_control(self, run_id, payload):
        self.observe_host()
        request = table(payload, "control_preview", "action expected_revision", PAPER_FIELDS)
        operation = self._paper_command(request)
        run = self.store.get_run(run_id)
        if run is None:
            raise _error("UNKNOWN_RUN", "run_id", "找不到執行批次。")
        expected = integer(request["expected_revision"], "expected_revision", 1, 2**53 - 1)
        if expected != run["revision"]:
            raise _error("STALE_RUN", "expected_revision", "執行狀態已改變，請讀回後重新預覽。")
        confirmation = self._paper_token(run, operation)
        result = self._paper_effect(deepcopy(run["state"]), operation, "preview-" + confirmation[:28])
        return {"confirmation": confirmation, "summary": {"operation": operation, "result": result}}

    def research(self, payload):
        from .workshop_research import demo_bars, evaluate_bars

        request = table(payload, "research", "deck_id deck_version model", "bars")
        key = identifier(request["deck_id"], "deck_id")
        version = integer(request["deck_version"], "deck_version", 1, 2**53 - 1)
        deck = self.store.read_deck(key, version)
        if deck is None:
            raise _error("UNKNOWN_DECK_VERSION", "deck_version", "找不到固定的研究組合版本。")
        model = choice(request["model"], "model", "ticks", "ohlc")
        if model == "ohlc" and smart_catalog.requires_smart(deck):
            raise _error("SMART_TICKS_REQUIRED", "model", "智慧單範例依賴逐筆成交與事件順序，請選逐筆回放。")
        result = (self.exercise(deck, include_result=smart_catalog.requires_smart(deck)) if model == "ticks"
                  else evaluate_bars(compile_graph(deck), request.get("bars", demo_bars())))
        return {"deck_id": key, "deck_version": version, "flow_id": compile_flow(deck)["flow_id"],
                "model": model, "result": result}

    def migrate(self, payload, *, commit):
        from .workshop_v3_migration import preview_migration

        request = table(payload, "import", "source document preview_id" if commit else "source document")
        preview = preview_migration(request["source"], request["document"])
        if not commit:
            return preview
        if preview["preview_id"] != request["preview_id"]:
            raise _error("STALE_IMPORT_PREVIEW", "preview_id", "匯入來源已變，請先重新預覽。")
        for row in preview["rows"]:
            if row["status"] != "valid":
                continue
            deck = row["deck"]
            try:
                evidence = self.exercise(deck)
                self.store.publish(deck, {**evidence, "provenance": "legacy-import"})
            except ProgramError as error:
                row.update(status="invalid", diagnostic=error.diagnostic())
            else:
                row["status"] = "imported"
        return preview


def _write_credential(path, token):
    options = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, options, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(token + "\n")


@contextmanager
def own_service(directory: Path, *, v4_enabled=False):
    from .workshop_v3_store import EngineStore, ServiceLock

    port = integer(int(os.environ.get("STEAMER_V3_PORT", "8000")), "port", 1, 65535)
    hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1:5173", "localhost:5173"})
    origins = frozenset({f"http://{host}" for host in hosts} | set(DESKTOP_ORIGINS[:2]))
    authority = LocalAuthority.issue(hosts, origins)
    with ServiceLock(directory):
        store = EngineStore(directory / "workshop-v3.sqlite3")
        store.mark_interrupted()
        store.activity.interrupt_on_startup()
        service = WorkshopService(store, authority, v4_enabled=v4_enabled)
        service.seed_catalog()
        _write_credential(directory / "author.token", authority.author_token)
        _write_credential(directory / "operator.token", authority.operator_token)
        from .acceptance_center import AcceptanceCenter
        service.acceptance = AcceptanceCenter(directory / "acceptance")
        try:
            yield service
        finally:
            service.acceptance.close()


def _json(value, status=200):
    return JSONResponse(value, status_code=status, headers={"Cache-Control": "no-store"})


async def _invoke(request, capabilities, operation, *, browser_session=False):
    service = getattr(request.app.state, "workshop_v3", None)
    if service is None:
        return _json({"detail": "第三代本機服務尚未啟動。"}, 503)
    fields = {key: request.headers.getlist(key) for key in ("host", "origin", "authorization")}
    if any(len(values) > 1 for values in fields.values()):
        return _json({"detail": "本機請求標頭不明確。"}, 400)
    origin = request.headers.get("origin")
    if browser_session and (not origin or request.method != "POST" or
                            request.headers.get("content-type", "").split(";")[0] != "application/json"):
        return _json({"detail": "請從工作台取得本機操作者會話。"}, 403)
    # Tauri's macOS/Linux application protocol has an exact built-in identity.
    if origin == "tauri://localhost":
        origin = "http://tauri.localhost"
    credentials = f"Bearer {service.authority.operator_token}" if browser_session else request.headers.get("authorization")
    peer = request.client.host if request.client else ""
    for capability in capabilities:
        decision = service.authority.authorize(peer=peer, host=request.headers.get("host", ""), origin=origin,
                                               authorization=credentials, capability=capability, body_size=0)
        if decision.allowed:
            break
    if not decision.allowed:
        service.access_audit.append({"kind": "denied", "reason": decision.reason, "capability": capabilities[0]})
        return _json({"detail": "此客戶端沒有本機操作權限。", "code": decision.reason},
                     401 if decision.reason == "credential_denied" else 403)
    try:
        raw = bytearray()
        if request.method in ("POST", "PUT"):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_BODY_BYTES:
                    return _json({"detail": "請求超過本機服務大小上限。"}, 413)
                raw.extend(chunk)
        data = decode_composition(bytes(raw)) if raw else {}
        value = await run_in_threadpool(operation, service, data)
        return _json(value)
    except ProgramError as error:
        code = error.code
        status = 404 if code.startswith("UNKNOWN") else 409 if (
            "STALE" in code or "CONFLICT" in code or "ACTIVE" in code or "REQUIRED" in code) else 422
        return _json({"detail": error.message, "diagnostic": error.diagnostic()}, status)
    except (ValueError, TypeError, RecursionError) as error:
        return _json({"detail": str(error)[:200], "code": "INVALID_REQUEST"}, 422)


@router.post("/session")
async def session(request: Request):
    return await _invoke(request, ("read",), lambda service, _: {"token": service.authority.operator_token},
                         browser_session=True)


@router.get("/health")
async def health_v3(request: Request):
    return await _invoke(request, ("read", "catalog"), lambda service, _: {"status": "ok", "protocol": 3})


@router.get("/catalog")
async def catalog(request: Request):
    return await _invoke(request, ("read", "catalog"), lambda service, _: service.catalog())


@router.post("/verify")
async def verify_pinned(request: Request):
    def run(service, data):
        from .workshop_v4_contract import deck_document

        doc = table(data, "verify", "id version")
        key = identifier(doc["id"], "id")
        version = integer(doc["version"], "version", 1, 2**53 - 1)
        graph = service.store.read_deck(key, version)
        if graph is None:
            raise _error("UNKNOWN_DECK_VERSION", "id", "找不到指定版本。")
        return service.verify(deck_document(graph, lambda *_: None))
    return await _invoke(request, ("preflight",), run)


@router.get("/acceptance")
async def acceptance_status(request: Request, selected: str | None = None):
    return await _invoke(request, ("diagnostics",), lambda service, _: service.acceptance.overview(selected))


@router.post("/acceptance")
async def acceptance_start(request: Request):
    def run(service, data):
        with service.start_gate:
            if service.closing:
                raise _error("SERVICE_CLOSING", "service", "服務正在關閉。")
            return service.acceptance.start(data)
    return await _invoke(request, ("diagnostics",), run)


@router.post("/acceptance/trade/{operation}")
async def acceptance_trade(operation: str, request: Request):
    # The browser may request an isolated local prompt, never approve it.
    host = request.headers.get("host", "")
    if (operation not in {"preview", "start", "recover"}
            or request.headers.get("origin") != "http://" + host
            or request.headers.get("content-type", "").split(";")[0] != "application/json"):
        return _json({"detail": "請從本機驗收中心操作。"}, 403)

    def run(service, data):
        with service.start_gate:
            if service.closing:
                raise _error("SERVICE_CLOSING", "service", "服務正在關閉。")
            if operation == "start" and service.store.has_active_run():
                raise _error("ACTIVE_RUN", "service", "請先完成或停止其他執行批次。")
            return service.acceptance.trade(operation, data)

    return await _invoke(request, ("control",), run)


@router.post("/acceptance/{key}/stop")
async def acceptance_stop(key: str, request: Request):
    return await _invoke(request, ("diagnostics",), lambda service, _: service.acceptance.stop(key))


@router.get("/acceptance/{key}/support")
async def acceptance_export(key: str, request: Request):
    return await _invoke(request, ("diagnostics",), lambda service, _: service.acceptance.export(key))


@router.get("/activity")
async def author_activity(request: Request):
    return await _invoke(request, ("read", "catalog"), lambda service, _: service.store.activity.snapshot())


@router.post("/activity")
async def begin_work(request: Request):
    def run(service, data):
        return service.store.activity.begin(table(data, "work", "title")["title"])
    return await _invoke(request, ("propose",), run)


@router.post("/activity/{work_id}/pulse")
async def pulse_work(work_id: str, request: Request):
    return await _invoke(request, ("propose",), lambda service, _: service.store.activity.change(
        identifier(work_id, "work_id"), ("drafting",), "drafting"))


@router.post("/activity/{work_id}/close")
async def close_work(work_id: str, request: Request):
    def run(service, data):
        outcome = choice(table(data, "work", "outcome")["outcome"], "outcome", "finished", "cancelled", "failed")
        return service.store.activity.change(identifier(work_id, "work_id"), ("drafting",), outcome)
    return await _invoke(request, ("propose",), run)


@router.post("/compile")
@router.post("/activity/{work_id}/compile")
async def compile_author(request: Request, work_id: str | None = None):
    return await _invoke(request, ("compile",), lambda s, d: s.author_operation("compile", d, work_id))


@router.post("/dry-run")
@router.post("/activity/{work_id}/dry-run")
async def dry_author(request: Request, work_id: str | None = None):
    return await _invoke(request, ("dry_run",), lambda s, d: s.author_operation("dry_run", d, work_id))


@router.post("/proposals")
@router.post("/activity/{work_id}/proposals")
async def publish_author(request: Request, work_id: str | None = None):
    return await _invoke(request, ("propose",), lambda s, d: s.author_operation("propose", d, work_id))


@router.post("/proposals/archive")
@router.post("/activity/{work_id}/proposals/archive")
async def archive_author(request: Request, work_id: str | None = None):
    return await _invoke(request, ("propose",), lambda s, d: s.author_operation("archive", d, work_id))


@router.get("/profiles")
async def profiles(request: Request):
    return await _invoke(request, ("read",), lambda service, _: service.store.list_profiles())


@router.put("/profiles/{profile_id}")
async def save_profile(profile_id: str, request: Request):
    return await _invoke(request, ("settings",), lambda service, data: service.put_profile(profile_id, data))


@router.post("/preflight")
async def preflight_v3(request: Request):
    def run(service, data):
        item = table(data, "preflight", "profile_id revision")
        return service.preview(item["profile_id"], item["revision"])[0]

    return await _invoke(request, ("preflight",), run)


@router.post("/verify-batch")
async def verify_batch_v3(request: Request):
    return await _invoke(request, ("preflight",), lambda service, data: service.verify_batch(data))


@router.post("/runs")
async def start_v3(request: Request):
    def run(service, data):
        with service.start_gate:
            if service.closing:
                raise _error("SERVICE_CLOSING", "service", "本機服務正在結束，請先重新啟動。")
            if service.acceptance.active and getattr(service.acceptance.process, "stdin", None) is not None:
                raise _error("ACTIVE_ACCEPTANCE", "service", "連線驗收期間不能另開批次。")
            return service.start(data)

    return await _invoke(request, ("start",), run)


@router.post("/service/shutdown")
async def shutdown_service(request: Request):
    def run(service, data):
        table(data, "shutdown", "")
        shutdown = getattr(request.app.state, "workshop_v3_shutdown", None)
        if shutdown is None:
            raise _error("SHUTDOWN_UNAVAILABLE", "service", "請從啟動視窗結束這個服務。")
        with service.start_gate:
            if service.acceptance.active:
                raise _error("ACTIVE_ACCEPTANCE", "service", "請先停止驗收並等候程序結束。")
            if service.store.has_active_run():
                raise _error("ACTIVE_RUN", "service", "請先完成、停止並核對所有紙上執行。")
            service.closing = True
            shutdown()
        return {"status": "closing"}

    return await _invoke(request, ("control",), run)


@router.get("/runs")
async def list_runs(request: Request):
    return await _invoke(request, ("read",), lambda service, _: service.store.list_runs())


@router.get("/runs/{run_id}")
async def read_run(run_id: str, request: Request):
    def run(service, _):
        record = service.store.get_run(identifier(run_id, "run_id"))
        if record is None:
            raise _error("UNKNOWN_RUN", "run_id", "找不到執行批次。")
        return record

    return await _invoke(request, ("read",), run)


@router.post("/runs/{run_id}/control")
async def control_run(run_id: str, request: Request):
    return await _invoke(request, ("control",), lambda service, data: service.control(identifier(run_id, "run_id"), data))


@router.post("/runs/{run_id}/control-preview")
async def preview_control(run_id: str, request: Request):
    return await _invoke(request, ("paper",), lambda service, data: service.preview_control(identifier(run_id, "run_id"), data))


@router.post("/research")
async def research_v3(request: Request):
    return await _invoke(request, ("read",), lambda service, data: service.research(data))


@router.post("/import/preview")
async def preview_import(request: Request):
    return await _invoke(request, ("settings",), lambda service, data: service.migrate(data, commit=False))


@router.post("/import")
async def import_versions(request: Request):
    return await _invoke(request, ("settings",), lambda service, data: service.migrate(data, commit=True))


@router.get("/runs/{run_id}/diagnostics")
async def diagnostics(run_id: str, request: Request):
    def run(service, _):
        record = service.store.get_run(identifier(run_id, "run_id"))
        if record is None:
            raise _error("UNKNOWN_RUN", "run_id", "找不到執行批次。")
        state = record["state"]
        return {"id": record["id"], "revision": record["revision"], "status": state["status"],
                "source": record["plan"]["source"], "batch_plan_id": record["plan"]["batch_plan_id"],
                "diagnostics": state.get("diagnostics", []), "access": list(service.access_audit)}

    return await _invoke(request, ("diagnostics",), run)
