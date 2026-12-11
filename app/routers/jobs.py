from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dependencies import current_session, get_db, require_csrf
from app.models import Job
from app.routers._common import back
from app.security import SessionData
from app.services import job_manager
from app.web import render

router = APIRouter()


@router.get("/jobs")
def jobs_page(
    request: Request,
    status: str | None = None,
    db: Session = Depends(get_db),
    _user: SessionData = Depends(current_session),
):
    q = select(Job).order_by(Job.id.desc())
    if status:
        q = q.where(Job.status == status)
    return render(
        request,
        "jobs.html",
        {
            "jobs": db.execute(q.limit(200)).scalars().all(),
            "counts": job_manager.counts(db),
            "status": status,
        },
    )


@router.post("/jobs/{job_id}/retry")
def retry_job(
    job_id: int, db: Session = Depends(get_db), _user: SessionData = Depends(require_csrf)
):
    ok = job_manager.retry(db, job_id)
    return back(
        "/jobs", "再実行キューに登録しました" if ok else "再実行できない状態です", error=not ok
    )


@router.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: int, db: Session = Depends(get_db), _user: SessionData = Depends(require_csrf)
):
    ok = job_manager.cancel(db, job_id)
    return back("/jobs", "キャンセルしました" if ok else "キャンセルできない状態です", error=not ok)
