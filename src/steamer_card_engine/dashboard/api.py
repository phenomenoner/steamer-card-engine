from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import sqlite3

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware

from ..card_program import ProgramError
from ..deck_composition import decode_composition, preflight
from ..demo_workbench import MAX_REQUEST_BYTES, error_response, replay_demo
from ..paper_status import PaperStatusSource, read_paper_page, read_paper_status
from ..paper_operator_api import router as paper_operator_router
from ..standard_card_api import router as standard_card_router
from ..workshop_api import router as workshop_router
from ..workshop_v3_api import DESKTOP_ORIGINS, own_service, router as workshop_v3_router
from ..workshop_v4_api import AuthorWorkspace, router as workshop_v4_router
from .aggregator import DashboardDataError, build_card_detail, build_day_bundle, list_fixture_dates
from .fixtures import repo_root

logger = logging.getLogger(__name__)


class WorkshopDesktopOrigin:
    def __init__(self, app):
        self.app = app
        self.workshop = CORSMiddleware(app, allow_origins=list(DESKTOP_ORIGINS),
                                       allow_methods=["GET", "POST", "PUT"],
                                       allow_headers=["Content-Type", "Authorization"])

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/api/offline/workshop/"):
            await self.workshop(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def create_app(*, paper_source: PaperStatusSource | None = None, workshop_database: Path | None = None,
               workshop_v3_directory: Path | None = None, workshop_v4_enabled: bool | None = None) -> FastAPI:
    root = repo_root()
    frontend_dist = root / "frontend" / "dist"
    database = workshop_database or Path(
        os.environ.get("STEAMER_WORKSHOP_DATABASE") or root / ".state" / "workshop.sqlite3"
    )
    directory = workshop_v3_directory or Path(os.environ.get("STEAMER_V3_DATA") or database.parent / "v3")
    enable_v4 = os.environ.get("STEAMER_WORKSHOP_V4") == "1" if workshop_v4_enabled is None else workshop_v4_enabled

    @asynccontextmanager
    async def lifespan(app):
        with own_service(directory, v4_enabled=enable_v4) as service:
            app.state.workshop_v3 = service
            app.state.workshop_v4 = AuthorWorkspace(service) if enable_v4 else None
            stopping = asyncio.Event()

            async def track_host():
                while not stopping.is_set():
                    try:
                        await asyncio.wait_for(stopping.wait(), 2)
                    except TimeoutError:
                        try:
                            await run_in_threadpool(service.observe_host)
                        except sqlite3.Error:
                            logger.exception("Could not record interrupted workshop runs")

            tracker = asyncio.create_task(track_host())
            try:
                yield
            finally:
                stopping.set()
                await tracker
                app.state.workshop_v3 = None
                app.state.workshop_v4 = None

    app = FastAPI(
        title="Steamer Card Engine Mission Control",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.workshop_database = database
    app.add_middleware(WorkshopDesktopOrigin)
    app.include_router(standard_card_router)
    app.include_router(paper_operator_router)
    app.include_router(workshop_router)
    app.include_router(workshop_v3_router)
    app.include_router(workshop_v4_router)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/dates")
    def dates() -> list[dict]:
        return list_fixture_dates(root)

    def paper_response(reader) -> JSONResponse:
        if paper_source is None:
            raise HTTPException(503, detail="PAPER_SOURCE_NOT_CONFIGURED")
        try:
            status = reader(paper_source)
        except ProgramError as error:
            http_status = {
                "PAPER_ACCOUNT_MISSING": 404,
                "PAPER_CURSOR_REQUIRED": 409,
                "PAPER_CURSOR_MISMATCH": 409,
                "PAPER_CURSOR_AHEAD": 409,
            }.get(error.code, 503)
            raise HTTPException(http_status, detail=error.code) from error
        except (OSError, sqlite3.Error, ValueError, RecursionError) as error:
            raise HTTPException(503, detail="PAPER_SOURCE_UNAVAILABLE") from error
        return JSONResponse(status, headers={"Cache-Control": "no-store"})

    @app.get("/api/offline/paper/status")
    def paper_status() -> JSONResponse:
        return paper_response(read_paper_status)

    @app.get("/api/offline/paper/events")
    def paper_events(after: int = Query(0, ge=0, le=2**63 - 1),
                     limit: int = Query(20, ge=1, le=200),
                     cursor: str | None = Query(None, max_length=64)) -> JSONResponse:
        return paper_response(
            lambda source: read_paper_page(source, after=after, limit=limit, cursor=cursor),
        )

    @app.post("/api/offline/replay")
    async def demo_replay(request: Request) -> JSONResponse:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                return JSONResponse(error_response("Demo request exceeds 4096 bytes"), status_code=422)
            body.extend(chunk)
        result = await run_in_threadpool(replay_demo, bytes(body), repo=root)
        return JSONResponse(result, status_code=200 if result["status"] == "ok" else 422)

    @app.post("/api/offline/deck-preflight")
    async def deck_preflight(request: Request) -> JSONResponse:
        body = bytearray()
        async for part in request.stream():
            if len(body) + len(part) > 32_768:
                return JSONResponse(error_response("Deck request exceeds 32768 bytes"),
                                    status_code=413)
            body.extend(part)
        try:
            document = decode_composition(bytes(body))
            result = await run_in_threadpool(preflight, document)
        except (ProgramError, ValueError, RecursionError) as error:
            invalid = isinstance(error, ProgramError)
            diagnostic = error if invalid else ProgramError("INPUT_ERROR", "source", str(error))
            result = {
                "schema_version": "1", "phase": "deck_preflight",
                "status": "invalid" if invalid else "input_error",
                "diagnostics": [diagnostic.diagnostic()],
            }
            return JSONResponse(result, status_code=422 if invalid else 400)
        return JSONResponse(result)

    @app.get("/api/days/{date}/deck")
    def deck(date: str) -> dict:
        return build_day_bundle(date, root)["deck_view"]

    @app.get("/api/days/{date}/summary")
    def summary(date: str) -> dict:
        return build_day_bundle(date, root)["daily_summary"]

    @app.get("/api/days/{date}/cards")
    def cards(date: str) -> list[dict]:
        return build_day_bundle(date, root)["strategy_card_summaries"]

    @app.get("/api/days/{date}/lanes/{lane}/cards/{card_id}")
    def card_detail(date: str, lane: str, card_id: str) -> dict:
        return build_card_detail(date, lane, card_id, root)

    @app.get("/api/days/{date}/compare")
    def compare(date: str) -> dict:
        return build_day_bundle(date, root)["compare"]

    @app.get("/api/days/{date}/events")
    def events(date: str) -> dict:
        bundle = build_day_bundle(date, root)
        return {
            "date": date,
            "fixture": bundle["fixture"],
            "event_timeline": bundle["event_timeline"],
            "anomalies": bundle["anomalies"],
        }

    @app.get("/api/days/{date}/transactions")
    def transactions(date: str) -> dict:
        return build_day_bundle(date, root)["transaction_surface"]

    @app.get("/api/days/{date}/snapshots/{snapshot_id}")
    def snapshot(date: str, snapshot_id: str) -> dict:
        bundle = build_day_bundle(date, root)
        try:
            payload = bundle["snapshots"][snapshot_id]
        except KeyError as error:
            raise HTTPException(status_code=404, detail=f"unknown snapshot: {snapshot_id}") from error
        return {"date": date, "snapshot_id": snapshot_id, "payload": payload}

    @app.exception_handler(DashboardDataError)
    async def dashboard_data_error_handler(_request, error: DashboardDataError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    if (frontend_dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="assets")

    @app.get("/")
    def root_index():
        index_path = frontend_dist / "index.html"
        if index_path.exists():
            return FileResponse(index_path)
        return {
            "message": "Mission Control frontend is not built yet.",
            "next_step": "Run `npm install && npm run build` in ./frontend, then reload /.",
        }

    return app
