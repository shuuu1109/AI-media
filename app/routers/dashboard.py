from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.dependencies import current_session, get_db, require_csrf
from app.models import Job, JobStatus, Notification, Project, ProjectStatus
from app.schemas import StatusResponse
from app.security import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    SessionData,
    authenticate,
    create_session_cookie,
    login_throttle,
)
from app.services import job_manager, runtime_flags
from app.services.budget_manager import BudgetService
from app.services.cache import cache_stats
from app.services.pipeline import projects_this_month
from app.web import render

router = APIRouter()


def _project_counts(db: Session) -> dict[str, int]:
    rows = db.execute(select(Project.status, func.count()).group_by(Project.status)).all()
    return {s: int(n) for s, n in rows}


@router.get("/login")
def login_page(request: Request):
    return render(request, "login.html", {"login_disabled": not get_settings().admin_password_hash})


@router.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    key = request.client.host if request.client else "unknown"
    if login_throttle.blocked(key):
        return render(
            request,
            "login.html",
            {"error": "試行回数が多すぎます。15分後に再試行してください。"},
            status_code=429,
        )
    if not authenticate(username, password):
        login_throttle.failure(key)
        return render(
            request,
            "login.html",
            {"error": "ユーザー名またはパスワードが違います。"},
            status_code=401,
        )
    login_throttle.reset(key)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(
        SESSION_COOKIE,
        create_session_cookie(username),
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="strict",
        secure=get_settings().is_production,
        path="/",
    )
    return resp


@router.post("/logout")
def logout(_user: SessionData = Depends(require_csrf)):
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.get("/")
def dashboard(
    request: Request, db: Session = Depends(get_db), _user: SessionData = Depends(current_session)
):
    budget = BudgetService().summary(db)
    projects = (
        db.execute(select(Project).order_by(Project.updated_at.desc()).limit(8)).scalars().all()
    )
    failed_jobs = (
        db.execute(
            select(Job)
            .where(Job.status.in_([JobStatus.FAILED, JobStatus.BLOCKED]))
            .order_by(Job.id.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )
    notes = (
        db.execute(select(Notification).order_by(Notification.id.desc()).limit(8)).scalars().all()
    )
    awaiting = sum(1 for p in projects if p.status == ProjectStatus.AWAITING_APPROVAL)
    return render(
        request,
        "dashboard.html",
        {
            "budget": budget,
            "projects": projects,
            "failed_jobs": failed_jobs,
            "notes": notes,
            "job_counts": job_manager.counts(db),
            "project_counts": _project_counts(db),
            "cache": cache_stats(db),
            "awaiting": awaiting,
            "max_projects": get_settings().max_monthly_projects,
            "month_projects": projects_this_month(db),
        },
    )


@router.get("/api/status", response_model=StatusResponse)
def api_status(db: Session = Depends(get_db), _user: SessionData = Depends(current_session)):
    return {
        "app": get_settings().app_name,
        "flags": runtime_flags.snapshot(db),
        "budget": BudgetService().summary(db),
        "jobs": job_manager.counts(db),
        "projects": _project_counts(db),
        "cache": cache_stats(db),
    }
