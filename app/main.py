"""FastAPI application (admin dashboard, optimised for iPhone)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import get_settings
from app.database import session_scope
from app.dependencies import LoginRequired
from app.routers import (
    analytics,
    approvals,
    budget,
    channels,
    dashboard,
    jobs,
    projects,
    publishing,
    settings,
    studio,
    topics,
)
from app.security import SECURITY_HEADERS
from app.services.bootstrap import configure_logging, sync_channels

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging()
    s = get_settings()
    if s.secret_key_is_ephemeral:
        log.warning("APP_SECRET_KEY is not set; using an ephemeral key (sessions reset on restart)")
    if not s.admin_password_hash:
        log.warning(
            "ADMIN_PASSWORD_HASH is not set; login is disabled. Run: python -m app.cli hash-password"
        )
    with session_scope() as session:
        sync_channels(session)
    yield


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title=s.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url=None if s.is_production else "/api/docs",
        redoc_url=None,
        openapi_url=None if s.is_production else "/api/openapi.json",
    )
    app.mount(
        "/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static"
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        if get_settings().is_production:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(LoginRequired)
    async def login_redirect(request: Request, _exc: LoginRequired):  # type: ignore[no-untyped-def]
        return RedirectResponse("/login", status_code=303)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    for router in (
        dashboard,
        channels,
        topics,
        projects,
        jobs,
        budget,
        approvals,
        publishing,
        analytics,
        settings,
        studio,
    ):
        app.include_router(router.router)
    return app


app = create_app()
