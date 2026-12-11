"""Jinja2 templating helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from app.database import session_scope
from app.models import ProjectStatus
from app.security import SESSION_COOKIE, read_session_cookie
from app.services import runtime_flags

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def yen(value: Any) -> str:
    if value is None:
        return "-"
    return (
        f"¥{Decimal(str(value)):,.0f}"
        if Decimal(str(value)) >= 100
        else f"¥{Decimal(str(value)):,.2f}"
    )


def jst(value: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if value is None:
        return "-"
    aware = value if value.tzinfo else value.replace(tzinfo=UTC)
    return aware.astimezone(ZoneInfo(get_settings().timezone)).strftime(fmt)


templates.env.filters["yen"] = yen
templates.env.filters["jst"] = jst
templates.env.globals["status_labels"] = ProjectStatus.LABELS_JA


def render(
    request: Request, name: str, context: dict[str, Any] | None = None, status_code: int = 200
):
    user = read_session_cookie(request.cookies.get(SESSION_COOKIE))
    with session_scope() as session:
        flags = runtime_flags.snapshot(session)
    ctx = {
        "request": request,
        "user": user,
        "csrf_token": user.csrf if user else "",
        "flags": flags,
        "app_name": get_settings().app_name,
        "nav": request.url.path,
    }
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
