from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dependencies import current_session, get_db, require_csrf
from app.models import Channel, CompetitorChannel, CompetitorVideo, Topic
from app.routers._common import back
from app.schemas import ManualTopic
from app.security import SessionData
from app.services import job_manager
from app.services.deduplication import find_duplicate, fingerprint
from app.services.pipeline import MonthlyProjectLimitError, create_project
from app.services.topic_scoring import LABELS_JA, score_topic
from app.web import render

router = APIRouter()


@router.get("/topics")
def topics_page(
    request: Request,
    channel: str | None = None,
    db: Session = Depends(get_db),
    _user: SessionData = Depends(current_session),
):
    q = select(Topic).order_by(
        Topic.status == "duplicate", Topic.score_total.desc(), Topic.id.desc()
    )
    if channel:
        q = q.where(Topic.channel_id == channel)
    topics = db.execute(q.limit(100)).scalars().all()
    channels = db.execute(select(Channel).order_by(Channel.id)).scalars().all()
    competitors = (
        db.execute(select(CompetitorChannel).order_by(CompetitorChannel.id)).scalars().all()
    )
    top_videos = (
        db.execute(
            select(CompetitorVideo).order_by(CompetitorVideo.relative_growth.desc()).limit(10)
        )
        .scalars()
        .all()
    )
    return render(
        request,
        "topics.html",
        {
            "topics": topics,
            "channels": channels,
            "selected": channel,
            "labels": LABELS_JA,
            "competitors": competitors,
            "top_videos": top_videos,
        },
    )


@router.post("/topics")
def add_topic(
    channel_id: str = Form(...),
    title: str = Form(...),
    summary: str = Form(""),
    keywords: str = Form(""),
    db: Session = Depends(get_db),
    _user: SessionData = Depends(require_csrf),
):
    try:
        data = ManualTopic(
            channel_id=channel_id,
            title=title,
            summary=summary,
            keywords=[k.strip() for k in keywords.split(",") if k.strip()],
        )
    except ValidationError as exc:
        return back("/topics", f"入力エラー: {exc.errors()[0]['msg']}", error=True)
    if db.get(Channel, data.channel_id) is None:
        return back("/topics", "チャンネルが存在しません", error=True)
    existing = db.execute(
        select(Topic.id, Topic.title).where(Topic.channel_id == data.channel_id)
    ).all()
    dup = find_duplicate(data.title, [(r.id, r.title) for r in existing])
    scoring = score_topic(data.title, data.summary, similarity_to_existing=dup.similarity)
    db.add(
        Topic(
            channel_id=data.channel_id,
            title=data.title,
            summary=data.summary,
            keywords=data.keywords,
            source_kind="manual",
            fingerprint=fingerprint(data.title),
            status="duplicate" if dup.is_duplicate else "new",
            score_total=scoring["total"],
            score_breakdown=scoring["breakdown"],
            similarity=dup.similarity,
            duplicate_of_id=dup.best_match_id if dup.is_duplicate else None,
        )
    )
    return back(
        "/topics", "企画候補を追加しました" + ("（重複の可能性あり）" if dup.is_duplicate else "")
    )


@router.post("/topics/{topic_id}/project")
def start_project(
    topic_id: int,
    style: str = Form(""),
    db: Session = Depends(get_db),
    _user: SessionData = Depends(require_csrf),
):
    topic = db.get(Topic, topic_id)
    if topic is None:
        return back("/topics", "企画が見つかりません", error=True)
    if topic.status == "duplicate":
        return back("/topics", "重複企画は制作できません", error=True)
    try:
        project = create_project(db, topic, style or None)
    except (MonthlyProjectLimitError, PermissionError) as exc:
        return back("/topics", str(exc), error=True)
    return back(f"/projects/{project.id}", "制作を開始しました（ワーカーで順次処理されます）")


@router.post("/topics/{topic_id}/reject")
def reject_topic(
    topic_id: int, db: Session = Depends(get_db), _user: SessionData = Depends(require_csrf)
):
    topic = db.get(Topic, topic_id)
    if topic is not None:
        topic.status = "rejected"
    return back("/topics", "却下しました")


@router.post("/topics/competitors")
def add_competitor(
    channel_id: str = Form(...),
    youtube_channel_id: str = Form(...),
    db: Session = Depends(get_db),
    _user: SessionData = Depends(require_csrf),
):
    ycid = youtube_channel_id.strip()
    if not (
        ycid.startswith("UC")
        and 20 <= len(ycid) <= 30
        and ycid.replace("-", "").replace("_", "").isalnum()
    ):
        return back("/topics", "YouTubeチャンネルID（UC...）を入力してください", error=True)
    job_manager.enqueue(
        db, "competitor", channel_id=channel_id, payload={"youtube_channel_id": ycid}, dedupe=False
    )
    return back("/topics", "競合調査ジョブを登録しました")
