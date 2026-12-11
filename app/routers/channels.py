from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dependencies import current_session, get_db, require_csrf
from app.models import AuditLog, Channel
from app.routers._common import back
from app.security import SessionData
from app.services import job_manager
from app.web import render

router = APIRouter()


@router.get("/channels")
def channels_page(
    request: Request, db: Session = Depends(get_db), _user: SessionData = Depends(current_session)
):
    channels = db.execute(select(Channel).order_by(Channel.id)).scalars().all()
    return render(request, "channels.html", {"channels": channels})


@router.post("/channels/{channel_id}/toggle")
def toggle(
    channel_id: str, db: Session = Depends(get_db), user: SessionData = Depends(require_csrf)
):
    ch = db.get(Channel, channel_id)
    if ch is None:
        return back("/channels", "チャンネルが見つかりません", error=True)
    ch.enabled = not ch.enabled
    db.add(
        AuditLog(
            actor=user.username,
            action="channel_toggle",
            target=channel_id,
            detail={"enabled": ch.enabled},
        )
    )
    return back("/channels", f"{ch.name_ja}: {'有効' if ch.enabled else '無効'}にしました")


@router.post("/channels/{channel_id}/discover")
def discover(
    channel_id: str, db: Session = Depends(get_db), _user: SessionData = Depends(require_csrf)
):
    ch = db.get(Channel, channel_id)
    if ch is None or not ch.enabled:
        return back("/channels", "無効なチャンネルではネタ収集できません", error=True)
    job_manager.enqueue(db, "discover", channel_id=channel_id, payload={"limit": 10})
    return back("/topics", "ネタ収集ジョブを登録しました（ワーカーで実行されます）")
