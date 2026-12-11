"""FastAPI dependencies."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import get_engine
from app.security import SESSION_COOKIE, SessionData, check_csrf, read_session_cookie

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class LoginRequired(Exception):
    """Raised for unauthenticated HTML requests; handled by a redirect to /login."""


def get_db(request: Request) -> Iterator[Session]:
    """Read-only requests use deferred transactions; writes take the lock up front.

    BEGIN IMMEDIATE for POST avoids SQLite snapshot upgrade failures when the
    worker commits between this request's read and its write.
    """
    engine = get_engine()
    if request.method not in SAFE_METHODS:
        engine = engine.execution_options(sqlite_immediate=True)
    session = Session(bind=engine, expire_on_commit=False)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def current_session(request: Request) -> SessionData:
    data = read_session_cookie(request.cookies.get(SESSION_COOKIE))
    if data is None:
        if request.url.path.startswith("/api/"):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required")
        raise LoginRequired()
    return data


async def require_csrf(
    request: Request, user: SessionData = Depends(current_session)
) -> SessionData:
    token = request.headers.get("x-csrf-token")
    if token is None:
        content_type = request.headers.get("content-type", "")
        if "form" in content_type:
            form = await request.form()
            token = str(form.get("csrf_token") or "")
    if not check_csrf(user, token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
    return user
