"""FastAPI application entrypoint with trace_id correlation middleware and error handlers."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.chat_routes import chat_router
from app.api.errors import ApiError
from app.api.routes import router
from app.api.sip_routes import sip_router
from app.config import Settings, get_settings
from app.infrastructure.db import connect_sqlite, init_db
from app.infrastructure.logging_config import (
    configure_logging,
    get_trace_id,
    log_event,
    new_trace_id,
    reset_trace_id,
    set_trace_id,
)
from app.infrastructure.price_provider import GoldPriceProvider

SAFE_TRACE_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def create_app(
    settings: Settings | None = None,
    *,
    price_provider: GoldPriceProvider | None = None,
) -> FastAPI:
    """Create and configure the Kuber.AI FastAPI application instance."""
    resolved_settings = settings or get_settings()
    logger = configure_logging(resolved_settings.log_level)

    db_conn = connect_sqlite(resolved_settings.database_path)
    init_db(db_conn)
    db_lock = threading.RLock()

    resolved_provider = price_provider or GoldPriceProvider(
        mode=resolved_settings.price_provider_mode,
        demo_price_per_gram_inr=resolved_settings.demo_gold_price_per_gram_inr,
        cache_ttl_seconds=resolved_settings.price_cache_ttl_seconds,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            with db_lock:
                db_conn.close()

    app = FastAPI(
        title="Simplify Money - Kuber.AI Digital Gold Service",
        version=resolved_settings.app_version,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.db_conn = db_conn
    app.state.db_lock = db_lock
    app.state.price_provider = resolved_provider

    @app.middleware("http")
    async def trace_id_middleware(request: Request, call_next):
        incoming_trace = request.headers.get("X-Trace-Id", "").strip()
        trace_id = incoming_trace if SAFE_TRACE_PATTERN.match(incoming_trace) else new_trace_id()
        token = set_trace_id(trace_id)
        started = time.perf_counter()
        log_event(
            logger,
            "request_received",
            method=request.method,
            path=request.url.path,
        )
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Trace-Id"] = trace_id
            return response
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            log_event(
                logger,
                "response_sent",
                level=logging.INFO if status_code < 500 else logging.ERROR,
                method=request.method,
                path=request.url.path,
                status_code=status_code,
                duration_ms=duration_ms,
            )
            reset_trace_id(token)

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        trace_id = get_trace_id()
        content = {
            "code": exc.code,
            "detail": exc.detail,
            "trace_id": trace_id,
            **exc.extra,
        }
        return JSONResponse(
            status_code=exc.status_code,
            content=content,
            headers={"X-Trace-Id": trace_id} if trace_id else None,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        trace_id = get_trace_id()
        errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "Invalid input")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "code": "validation_error",
                "detail": "Invalid request payload.",
                "errors": errors,
                "trace_id": trace_id,
            },
            headers={"X-Trace-Id": trace_id} if trace_id else None,
        )

    app.include_router(router)
    app.include_router(sip_router)
    app.include_router(chat_router)

    repo_root = Path(__file__).resolve().parent.parent
    react_dist = repo_root / "frontend" / "dist"
    react_assets = react_dist / "assets"
    if react_assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(react_assets)), name="frontend-assets")

    fallback_index = Path(__file__).resolve().parent / "static" / "index.html"

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def serve_console() -> HTMLResponse:
        react_index = react_dist / "index.html"
        target = react_index if react_index.is_file() else fallback_index
        return HTMLResponse(content=target.read_text(encoding="utf-8"))

    return app


app = create_app()
