"""Own-channel analytics: fetch (YouTube Analytics API), aggregate, feed back.

Only metrics that YouTube actually reports for *our* channel are stored.
Mock mode produces clearly-labelled demo numbers.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AnalyticsSnapshot, BudgetEntry, Project, ReservationStatus, Upload
from app.services.deduplication import tokens

log = logging.getLogger(__name__)


def _demo_rows(video_id: str, start: date, end: date) -> list[dict[str, Any]]:
    seed = int(hashlib.sha256(video_id.encode()).hexdigest()[:8], 16)
    rows = []
    day = start
    i = 0
    while day <= end:
        views = max(0, (seed % 400) + 50 - i * 7)
        rows.append(
            {
                "day": day.isoformat(),
                "views": views,
                "estimatedMinutesWatched": views * 3.2,
                "averageViewDuration": 190.0,
                "likes": views // 25,
                "comments": views // 120,
                "subscribersGained": views // 60,
            }
        )
        day += timedelta(days=1)
        i += 1
    return rows


def fetch_for_uploads(session: Session, days: int = 7, client: Any = None) -> int:
    settings = get_settings()
    uploads = (
        session.execute(select(Upload).where(Upload.youtube_video_id.is_not(None))).scalars().all()
    )
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    count = 0
    for up in uploads:
        if settings.mock_mode or up.contains_mock:
            rows = _demo_rows(up.youtube_video_id or "", start, end)
            mock = True
        else:
            if client is None:
                from app.providers.youtube_analytics import YouTubeAnalyticsClient

                client = YouTubeAnalyticsClient()
            rows = client.daily_video_report(up.youtube_video_id, start, end)
            mock = False
        project = session.get(Project, up.project_id)
        for row in rows:
            snap = session.execute(
                select(AnalyticsSnapshot).where(
                    AnalyticsSnapshot.youtube_video_id == up.youtube_video_id,
                    AnalyticsSnapshot.day == row["day"],
                )
            ).scalar_one_or_none()
            if snap is None:
                snap = AnalyticsSnapshot(youtube_video_id=up.youtube_video_id, day=row["day"])
                session.add(snap)
            snap.upload_id = up.id
            snap.project_id = up.project_id
            snap.channel_id = project.channel_id if project else None
            snap.views = int(row.get("views", 0))
            snap.watch_minutes = float(row.get("estimatedMinutesWatched", 0))
            snap.average_view_duration = float(row.get("averageViewDuration", 0))
            snap.likes = int(row.get("likes", 0))
            snap.comments = int(row.get("comments", 0))
            snap.subscribers_gained = int(row.get("subscribersGained", 0))
            if "estimatedRevenue" in row:
                snap.estimated_revenue_jpy = Decimal(str(row["estimatedRevenue"]))
            snap.contains_mock = mock
            count += 1
    session.flush()
    return count


def project_summary(session: Session) -> list[dict[str, Any]]:
    rows = session.execute(
        select(
            AnalyticsSnapshot.project_id,
            func.sum(AnalyticsSnapshot.views),
            func.sum(AnalyticsSnapshot.watch_minutes),
            func.sum(AnalyticsSnapshot.subscribers_gained),
            func.sum(AnalyticsSnapshot.estimated_revenue_jpy),
            func.max(AnalyticsSnapshot.contains_mock),
        ).group_by(AnalyticsSnapshot.project_id)
    ).all()
    out = []
    for pid, views, minutes, subs, revenue, mock in rows:
        project = session.get(Project, pid) if pid else None
        spent = session.execute(
            select(func.coalesce(func.sum(BudgetEntry.actual_jpy), 0)).where(
                BudgetEntry.project_id == pid, BudgetEntry.status == ReservationStatus.SETTLED
            )
        ).scalar_one()
        views = int(views or 0)
        spent_d = Decimal(str(spent))
        out.append(
            {
                "project_id": pid,
                "title": project.title if project else "-",
                "channel_id": project.channel_id if project else None,
                "views": views,
                "watch_minutes": round(float(minutes or 0), 1),
                "subscribers_gained": int(subs or 0),
                "estimated_revenue_jpy": Decimal(str(revenue)) if revenue is not None else None,
                "spent_jpy": spent_d,
                "cost_per_1000_views": (spent_d / views * 1000).quantize(Decimal("0.01"))
                if views
                else None,
                "mock": bool(mock),
            }
        )
    out.sort(key=lambda r: r["views"], reverse=True)
    return out


def keyword_performance(session: Session, channel_id: str) -> dict[str, float]:
    """Relative performance per title token (0..4 bonus), used by topic scoring.

    Demo (mock) analytics are excluded so fake numbers never steer planning.
    """
    rows = session.execute(
        select(Project.title, func.sum(AnalyticsSnapshot.views))
        .join(AnalyticsSnapshot, AnalyticsSnapshot.project_id == Project.id)
        .where(Project.channel_id == channel_id, AnalyticsSnapshot.contains_mock.is_(False))
        .group_by(Project.id)
    ).all()
    if not rows:
        return {}
    avg = sum(int(v or 0) for _, v in rows) / len(rows)
    if avg <= 0:
        return {}
    scores: dict[str, list[float]] = {}
    for title, views in rows:
        ratio = int(views or 0) / avg
        for tok in tokens(title):
            scores.setdefault(tok, []).append(ratio)
    return {k: round(min(4.0, max(0.0, (sum(v) / len(v) - 1.0) * 2)), 2) for k, v in scores.items()}
