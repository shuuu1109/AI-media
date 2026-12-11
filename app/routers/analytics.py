from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.dependencies import current_session, get_db, require_csrf
from app.models import AnalyticsSnapshot
from app.routers._common import back
from app.security import SessionData
from app.services import job_manager
from app.services.analytics import project_summary
from app.web import render

router = APIRouter()


@router.get("/analytics")
def analytics_page(
    request: Request, db: Session = Depends(get_db), _user: SessionData = Depends(current_session)
):
    daily = db.execute(
        select(
            AnalyticsSnapshot.day,
            func.sum(AnalyticsSnapshot.views),
            func.max(AnalyticsSnapshot.contains_mock),
        )
        .group_by(AnalyticsSnapshot.day)
        .order_by(AnalyticsSnapshot.day.desc())
        .limit(30)
    ).all()
    daily = list(reversed(daily))
    peak = max((int(v or 0) for _, v, _ in daily), default=0)
    return render(
        request,
        "analytics.html",
        {
            "rows": project_summary(db),
            "daily": daily,
            "peak": peak,
        },
    )


@router.post("/analytics/refresh")
def refresh(db: Session = Depends(get_db), _user: SessionData = Depends(require_csrf)):
    job_manager.enqueue(db, "analytics", payload={"days": 28})
    return back("/analytics", "分析データ取得ジョブを登録しました")
