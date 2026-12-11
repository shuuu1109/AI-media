from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dependencies import current_session, get_db, require_csrf
from app.models import Approval, Project, ProjectStatus
from app.routers._common import back
from app.security import SessionData
from app.services import job_manager
from app.services.publisher import (
    PublishBlockedError,
    approval_blockers,
    approve,
    next_publish_slot,
    reject,
)
from app.web import render

router = APIRouter()


@router.get("/approvals")
def approvals_page(
    request: Request, db: Session = Depends(get_db), _user: SessionData = Depends(current_session)
):
    waiting = (
        db.execute(
            select(Project)
            .where(Project.status.in_([ProjectStatus.AWAITING_APPROVAL, ProjectStatus.ON_HOLD]))
            .order_by(Project.updated_at.desc())
        )
        .scalars()
        .all()
    )
    history = db.execute(select(Approval).order_by(Approval.id.desc()).limit(30)).scalars().all()
    blockers = {p.id: approval_blockers(p, ai_disclosure_confirmed=True) for p in waiting}
    # Suggested publish time from the channel's publish_times (prefilled, editable).
    slots = {}
    for p in waiting:
        slot = next_publish_slot(p.channel)
        slots[p.id] = slot.strftime("%Y-%m-%dT%H:%M") if slot else ""
    return render(
        request,
        "approvals.html",
        {"projects": waiting, "history": history, "blockers": blockers, "slots": slots},
    )


@router.post("/approvals/{project_id}/approve")
def approve_project(
    project_id: int,
    comment: str = Form(""),
    publish_at: str = Form(""),
    ai_disclosure_confirmed: str = Form(""),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    when = None
    if publish_at:
        try:
            when = datetime.fromisoformat(publish_at)
        except ValueError:
            return back("/approvals", "公開日時の形式が不正です", error=True)
    try:
        approve(db, project, user.username, comment, when, ai_disclosure_confirmed == "on")
    except PublishBlockedError as exc:
        return back("/approvals", str(exc), error=True)
    job_manager.enqueue(db, "upload", project_id=project.id, max_attempts=1)
    return back("/approvals", "承認しました。アップロードジョブを登録しました。")


@router.post("/approvals/{project_id}/reject")
def reject_project(
    project_id: int,
    comment: str = Form(""),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    try:
        reject(db, project, user.username, comment)
    except PublishBlockedError as exc:
        return back("/approvals", str(exc), error=True)
    return back("/approvals", "差し戻しました")
