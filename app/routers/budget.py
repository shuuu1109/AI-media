from __future__ import annotations

from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.dependencies import current_session, get_db, require_csrf
from app.models import AuditLog, BudgetEntry, ReservationStatus
from app.routers._common import back
from app.security import SessionData
from app.services.budget_manager import BudgetService, time_keys
from app.services.cache import cache_stats
from app.web import render

router = APIRouter()


@router.get("/budget")
def budget_page(
    request: Request, db: Session = Depends(get_db), _user: SessionData = Depends(current_session)
):
    settings = get_settings()
    _, month = time_keys()
    by_category = db.execute(
        select(BudgetEntry.category, func.coalesce(func.sum(BudgetEntry.actual_jpy), 0))
        .where(BudgetEntry.month_key == month, BudgetEntry.status == ReservationStatus.SETTLED)
        .group_by(BudgetEntry.category)
    ).all()
    entries = (
        db.execute(select(BudgetEntry).order_by(BudgetEntry.id.desc()).limit(100)).scalars().all()
    )
    return render(
        request,
        "budget.html",
        {
            "summary": BudgetService().summary(db),
            "by_category": {c: v for c, v in by_category},
            "category_limits": settings.budgets_yaml.get("category_limits", {}),
            "entries": entries,
            "cache": cache_stats(db),
            "pricing_verified": bool(settings.pricing_yaml.get("models") or {}),
        },
    )


@router.post("/budget/reconcile/{entry_id}")
def reconcile(
    entry_id: int,
    actual_jpy: str = Form(...),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    try:
        amount = Decimal(actual_jpy)
        if amount < 0:
            raise InvalidOperation
    except InvalidOperation:
        return back("/budget", "金額が不正です", error=True)
    db.commit()  # release read transaction before the service takes the write lock
    try:
        BudgetService().resolve_reconciliation(entry_id, amount, user.username)
    except LookupError:
        return back("/budget", "対象の照合待ちエントリがありません", error=True)
    db.add(
        AuditLog(
            actor=user.username,
            action="budget_reconcile",
            target=f"entry:{entry_id}",
            detail={"actual_jpy": str(amount)},
        )
    )
    return back("/budget", "請求額を確定しました")
