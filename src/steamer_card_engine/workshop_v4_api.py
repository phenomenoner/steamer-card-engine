"""Loopback authoring API and operator approval over the shared paper engine."""

from copy import deepcopy
import json
import sqlite3

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from .card_program import ProgramError, choice, digest, identifier, integer, table
from .deck_composition import decode_composition
from . import superpy_contract as broker
from .workshop_v3_api import _exercise_dataset, _json, broker_summary
from .workshop_v3_auth import MAX_BODY_BYTES
from .workshop_v4_contract import (
    BUILD, RULES, SUPPORTED_WRITES, deck_document, describe_fields, field_catalog, plain_text,
    preset_document, preview_suggestion, version,
)
from .workshop_v4_store import AuthorStore

PREFIX = "/api/offline/workshop/v4"
router = APIRouter(prefix=PREFIX)
AUTHORS = ("author",)
OPERATORS = ("operator",)
BOTH = AUTHORS + OPERATORS


class AuthorWorkspace:
    def __init__(self, engine):
        self.engine = engine
        self.store = AuthorStore(engine.store)

    def describe(self, actor):
        from .workshop_probes import describe_probes

        return {"workspace_id": self.store.workspace_id, "protocol": 4, "build": BUILD,
                "scope": "operator" if actor is None else "author",
                "permissions": (["describe", "catalog", "connections", "approve", "suggestions"] if actor is None else
                                ["describe", "catalog", "compile", "dry-run", "verify", "verify-batch", "request", "publish-with-approval", "status", "cancel"]),
                "sources": self.engine.catalog()["sources"], "fields": describe_fields(),"broker":broker.describe(),
                "data": {"exercise": "合成台股整股，智慧單採跨日合成行情，零股僅預覽", "clock": "Asia/Taipei", "quote_granularity": "逐筆行情",
                         "pool": "由合成行情的標的集合及卡牌現有規則決定", "no_trigger_is_evidence": "僅證明走完測例",
                         "verify-batch": {"schema":"steamer-verify-batch/v1","required":["schema","profile"],
                             "decks":"可附尚未上架、自成一版的草稿。未附時按組合 ID 與版本查目錄。",
                             "batch_plan_id":"選填。必須符合目前策略、來源和參數。可從 input 取得完整離線重播文件。",
                             "probes":describe_probes(),
                             "outputs":["verdict","automatic_verdict","probe_verdict","baseline","members","paths","probes","market","input","input_hash"]},
                         "verify": "依卡牌、接線與有效參數產生合成行情，核對選股、訊號、通知、零股預覽、跨日與分批、進出場和母子單。檢查 generator.nodes、verdict、gaps、各案例的 expected、result 與 failed_checks。僅本機模擬。"}}

    def catalog(self, query, kind, offset, limit):
        choices = ("all", "card", "deck", "preset")
        choice(kind, "kind", *choices)
        if len(query) > 100:
            raise ProgramError("INVALID_QUERY", "q", "搜尋文字太長。")
        integer(offset, "offset", 0, 1_000_000)
        integer(limit, "limit", 1, 100)
        existing = self.engine.catalog()
        forms = {"card": ("cards", field_catalog()), "deck": ("decks", existing["decks"]),
                 "preset": ("presets", self.store.presets())}
        results = {"sources": existing["sources"], "offset": offset, "limit": limit, "total": {}}
        needle = query.casefold().strip()
        for item, (key, rows) in forms.items():
            matching = [row for row in rows if needle in json.dumps(row, ensure_ascii=False).casefold()] if kind in (item, "all") else []
            results[key] = matching[offset:offset + limit]
            results["total"][key] = len(matching)
        return results

    def lookup(self, kind, key, rev):
        choice(kind, "kind", "card", "deck", "preset")
        identifier(key, "id")
        if kind == "card":
            result = next((item for item in field_catalog() if item["id"] == key), None)
        elif kind == "preset":
            result = self.store.preset(key, version(rev, "version"))
        else:
            result = self.deck(key, version(rev, "version"))
            if result is not None:
                document = deepcopy(result["deck"])
                refs = result["evidence"].get("authoring", {}).get("preset_refs", {})
                for node in document["cards"]:
                    if node["id"] in refs:
                        node.pop("preset", None)
                        ref = refs[node["id"]]
                        node["preset_ref"] = {"id": ref["id"], "version": ref["version"]}
                result = {**result, "document": document,"broker":broker_summary(result["deck"])}
        if result is None:
            raise ProgramError("UNKNOWN_CATALOG_ITEM", "id", "找不到指定的目錄項目。")
        return result

    def deck(self, key, rev):
        with self.store.connection() as db:
            row = db.execute("SELECT d.deck,d.evidence,a.id IS NOT NULL AS archived FROM v3_decks AS d "
                             "LEFT JOIN v3_archived_decks AS a ON a.id=d.id AND a.version=d.version "
                             "WHERE d.id=? AND d.version=?", (key, rev)).fetchone()
        if row is None:
            return None
        evidence = json.loads(row["evidence"])
        status = "archived" if row["archived"] else "available" if evidence.get("validated") is True else "invalid"
        return {"deck": json.loads(row["deck"]), "evidence": evidence, "status": status}

    def compile(self, document):
        return deck_document(document, self.store.preset)

    def _exercise(self, actor, compiled):
        evidence = self.engine.exercise(compiled["deck"], include_result=True, adapter=True)
        evidence.pop("flow_id")
        evidence |= {"execution_fingerprint": compiled["execution_fingerprint"], "rules": RULES}
        return self.store.put_exercise(actor, evidence)

    def dry_run(self, actor, document):
        return self._exercise(actor, self.compile(document))

    def queue(self, actor, data):
        request = table(data, "request", "workspace_id request_id action document", "base_version evidence_id")
        self.store.verify_workspace(request["workspace_id"])
        key = identifier(request["request_id"], "request_id")
        action = choice(request["action"], "action", *SUPPORTED_WRITES)
        base = request.get("base_version")
        if base is not None:
            version(base, "base_version")
        submission = digest({key: request.get(key) for key in ("action", "document", "base_version")})
        old = self.store.existing_submission(actor, key, submission)
        if old is not None:
            return old
        payload = {"action": action, "base_version": base, "submission_digest": submission}
        if action == "preset":
            document = preset_document(request["document"])
            title = document["title"]
        elif action == "deck":
            compiled = self.compile(request["document"])
            document = compiled["document"]
            title = document["name"]
            proof = None
            if request.get("evidence_id") is not None:
                proof = self.store.exercise(actor, identifier(request["evidence_id"], "evidence_id"))
                if proof is None or any((proof.get("rules") != RULES,
                                         proof.get("execution_fingerprint") != compiled["execution_fingerprint"],
                                         proof.get("broker",{}).get("revision") != broker.RULES,
                                         proof.get("source_hash") != _exercise_dataset(compiled["deck"],adapter=True).source_hash)):
                    raise ProgramError("EVIDENCE_CONFLICT", "evidence_id", "演練收據已失效或不符合這份草稿。")
            if proof is None:
                proof = self._exercise(actor, compiled)
            previous = self.deck(document["id"], base) if base is not None else None
            previous_fingerprint = previous["evidence"].get("authoring", {}).get("execution_fingerprint") if previous else None
            payload |= {"deck": compiled["deck"], "execution_fingerprint": compiled["execution_fingerprint"],
                        "preset_refs": compiled["preset_refs"], "evidence": proof,
                        "execution_equivalent": previous_fingerprint == compiled["execution_fingerprint"]}
        else:
            document = table(request["document"], "target", "id version")
            title = identifier(document["id"], "target.id")
            rev = version(document["version"], "target.version")
            row = self.store.preset(title, rev) if action.endswith("preset") else self.deck(title, rev)
            if row is None:
                raise ProgramError("UNKNOWN_CATALOG_ITEM", "target", "找不到這個固定版本。")
            if (row["status"] == "archived") == action.startswith("archive-"):
                raise ProgramError("VERSION_CONFLICT", "target", "版本目前已是指定狀態。")
        payload |= {"document": document, "title": title, "target": {"id": document["id"], "version": document["version"]}}
        return self.store.queue(actor, key, payload)

    def suggestion(self, data):
        request = table(data, "request", "document profile expected_revision")
        profile = request["profile"]
        if not isinstance(profile, dict):
            raise ProgramError("EXPECTED_TABLE", "profile", "請使用工作台目前的設定。")
        key = identifier(profile.get("id"), "profile.id")
        current = self.engine.store.get_profile(key)
        revision = request["expected_revision"]
        if revision is not None:
            version(revision, "expected_revision")
        if (None if current is None else current["revision"]) != revision:
            raise ProgramError("STALE_PROFILE", "expected_revision", "設定已更新，請重新讀取。")
        return preview_suggestion(request["document"], profile, revision, self.deck)


async def _call(request, roles, operation):
    workspace = getattr(request.app.state, "workshop_v4", None)
    if workspace is None:
        return _json({"detail": "這個引擎提供第三代入口。", "code": "V4_UNAVAILABLE"}, 404)
    if any(len(request.headers.getlist(key)) > 1 for key in ("host", "origin", "authorization")):
        return _json({"detail": "本機請求標頭不明確。"}, 400)
    auth = workspace.engine.authority
    origin = request.headers.get("origin")
    origin = "http://tauri.localhost" if origin == "tauri://localhost" else origin
    endpoint = {"peer": request.client.host if request.client else "", "host": request.headers.get("host", ""),
                "origin": origin, "capability": "read", "body_size": 0}
    local = auth.authorize(authorization=f"Bearer {auth.operator_token}", **endpoint)
    if not local.allowed:
        return _json({"detail": "工坊只接受已允許的本機連接。", "code": local.reason}, 403)
    try:
        actor = None
        if roles:
            credentials = request.headers.get("authorization", "")
            operator = auth.authorize(authorization=credentials, **endpoint).allowed
            if operator and "operator" not in roles:
                return _json({"detail": "這個動作需要作者連接。", "code": "CAPABILITY_DENIED"}, 403)
            if not operator:
                actor = await run_in_threadpool(workspace.store.authenticate, credentials.removeprefix("Bearer ")) if credentials.startswith("Bearer ") else None
                if actor is None:
                    return _json({"detail": "請使用目前工坊授予的作者連接。", "code": "CREDENTIAL_DENIED"}, 401)
                if "author" not in roles:
                    return _json({"detail": "這個動作需要操作者權限。", "code": "CAPABILITY_DENIED"}, 403)
        raw = bytearray()
        if request.method == "POST":
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_BODY_BYTES:
                    return _json({"detail": "請求超過本機服務大小上限。"}, 413)
                raw.extend(chunk)
        document = decode_composition(bytes(raw)) if raw else {}
        return _json(await run_in_threadpool(operation, workspace, actor, document))
    except ProgramError as exc:
        status = (404 if exc.code.startswith("UNKNOWN_") else 403 if exc.code == "AUTHOR_REVOKED" else
                  409 if exc.code == "ACTIVE_EXERCISE" or any(
                      part in exc.code for part in ("STALE", "CONFLICT", "REQUIRED", "FINAL", "CAPACITY")) else 422)
        return _json({"detail": exc.message, "code": exc.code, "diagnostic": exc.diagnostic()}, status)
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return _json({"detail": "工坊正在處理寫入，請先讀回請求狀態。", "code": "WORKSPACE_BUSY"}, 409)
        raise
    except (ValueError, TypeError, RecursionError):
        return _json({"detail": "請檢查 JSON 格式與欄位型別。", "code": "INVALID_REQUEST"}, 422)


@router.get("/health")
async def health(request: Request):
    def read(workspace, actor, data):
        return {"status": "ok", "service": "steamer-workshop-v4", "protocol": 4,
                **({"data_directory": str(workspace.store.path.parent.resolve())} if not request.headers.get("origin") else {})}
    return await _call(request, (), read)


@router.get("/describe")
async def describe(request: Request):
    return await _call(request, BOTH, lambda w, a, _: w.describe(a))


@router.get("/catalog")
async def catalog(request: Request, q: str = "", kind: str = "all", offset: int = 0, limit: int = 50):
    return await _call(request, BOTH, lambda w, a, _: w.catalog(q, kind, offset, limit))


@router.get("/lookup/{kind}/{key}")
async def lookup(request: Request, kind: str, key: str, version: int | None = None):
    return await _call(request, BOTH, lambda w, a, _: w.lookup(kind, key, version))


@router.post("/compile")
async def compile_draft(request: Request):
    return await _call(request, AUTHORS, lambda w, a, d: w.compile(d))


@router.post("/dry-run")
async def exercise(request: Request):
    return await _call(request, AUTHORS, lambda w, a, d: w.dry_run(a, d))


@router.post("/verify")
async def verify_draft(request: Request):
    return await _call(request, AUTHORS, lambda w, a, d: w.engine.verify(w.compile(d)))


@router.post("/verify-batch")
async def verify_batch_draft(request: Request):
    from .workshop_batch_verify import verify_document

    def run(workspace, _, data):
        with workspace.engine.verification_slot():
            return verify_document(data, workspace)

    return await _call(request, AUTHORS, run)


@router.get("/operator")
async def operator(request: Request):
    return await _call(request, OPERATORS, lambda w, a, _: w.store.overview())


@router.post("/connections")
async def connect(request: Request):
    def issue(workspace, actor, data):
        doc = table(data, "connection", "workspace_id label")
        workspace.store.verify_workspace(doc["workspace_id"])
        return workspace.store.issue(plain_text(doc["label"], "connection.label", 60))
    return await _call(request, OPERATORS, issue)


@router.post("/connections/revoke")
async def revoke_connection(request: Request):
    def revoke(workspace, actor, data):
        doc = table(data, "connection", "workspace_id author_id")
        workspace.store.verify_workspace(doc["workspace_id"])
        return workspace.store.revoke_author(identifier(doc["author_id"], "author_id"))
    return await _call(request, OPERATORS, revoke)


def _approval(workspace, data, *, approve):
    doc = table(data, "approval", "workspace_id author_id request_id digest")
    workspace.store.verify_workspace(doc["workspace_id"])
    return workspace.store.approval(identifier(doc["author_id"], "author_id"),
                                    identifier(doc["request_id"], "request_id"), doc["digest"], approve=approve)


@router.post("/operator/approve")
async def approve(request: Request):
    return await _call(request, OPERATORS, lambda w, a, d: _approval(w, d, approve=True))


@router.post("/operator/revoke")
async def revoke_approval(request: Request):
    return await _call(request, OPERATORS, lambda w, a, d: _approval(w, d, approve=False))


@router.post("/requests")
async def submit_request(request: Request):
    return await _call(request, AUTHORS, lambda w, a, d: w.queue(a, d))


@router.get("/requests/{request_id}")
async def request_status(request: Request, request_id: str):
    return await _call(request, AUTHORS, lambda w, a, d: w.store.status(a, identifier(request_id, "request_id")))


def _author_effect(workspace, actor, data, operation):
    doc = table(data, "request", "workspace_id request_id")
    workspace.store.verify_workspace(doc["workspace_id"])
    return operation(actor, identifier(doc["request_id"], "request_id"))


@router.post("/publish")
async def publish(request: Request):
    return await _call(request, AUTHORS, lambda w, a, d: _author_effect(w, a, d, w.store.publish))


@router.post("/cancel")
async def cancel(request: Request):
    return await _call(request, AUTHORS, lambda w, a, d: _author_effect(w, a, d, w.store.cancel))


@router.post("/suggestions/preview")
async def suggestions(request: Request):
    return await _call(request, OPERATORS, lambda w, a, d: w.suggestion(d))
