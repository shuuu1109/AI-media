"""Non-monetary usage counters (TTS characters/seconds, AI images, YouTube quota)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import UsageEvent
from app.services.budget_manager import time_keys


def record(
    session: Session,
    kind: str,
    amount: float,
    *,
    engine: str = "",
    paid: bool = False,
    project_id: int | None = None,
    channel_id: str | None = None,
    meta: dict[str, Any] | None = None,
) -> UsageEvent:
    day, month = time_keys()
    ev = UsageEvent(
        kind=kind,
        engine=engine,
        amount=float(amount),
        paid=paid,
        project_id=project_id,
        channel_id=channel_id,
        day_key=day,
        month_key=month,
        meta=meta or {},
    )
    session.add(ev)
    session.flush()
    return ev


def total(
    session: Session,
    kind: str,
    *,
    day: str | None = None,
    month: str | None = None,
    channel_id: str | None = None,
    project_id: int | None = None,
) -> float:
    q = select(func.coalesce(func.sum(UsageEvent.amount), 0)).where(UsageEvent.kind == kind)
    if day:
        q = q.where(UsageEvent.day_key == day)
    if month:
        q = q.where(UsageEvent.month_key == month)
    if channel_id:
        q = q.where(UsageEvent.channel_id == channel_id)
    if project_id is not None:
        q = q.where(UsageEvent.project_id == project_id)
    return float(session.execute(q).scalar_one())


def monthly_summary(session: Session) -> list[dict[str, Any]]:
    _, month = time_keys()
    rows = session.execute(
        select(
            UsageEvent.kind,
            UsageEvent.engine,
            UsageEvent.paid,
            func.sum(UsageEvent.amount),
            func.count(),
        )
        .where(UsageEvent.month_key == month)
        .group_by(UsageEvent.kind, UsageEvent.engine, UsageEvent.paid)
    ).all()
    return [
        {"kind": k, "engine": e, "paid": bool(p), "amount": float(a or 0), "events": int(n)}
        for k, e, p, a, n in rows
    ]
