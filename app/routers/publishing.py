from __future__ import annotations

import hmac
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.dependencies import current_session, get_db, require_csrf
from app.models import AuditLog, Channel, Project, ProjectStatus, Upload
from app.routers._common import back
from app.security import SessionData
from app.services import job_manager
from app.services.publisher import upload_blockers
from app.web import render

router = APIRouter()
STATE_COOKIE = "ams_oauth_state"


@router.get("/publishing")
def publishing_page(
    request: Request, db: Session = Depends(get_db), _user: SessionData = Depends(current_session)
):
    from app.providers.youtube import YouTubeClient

    uploads = db.execute(select(Upload).order_by(Upload.id.desc()).limit(100)).scalars().all()
    approved = (
        db.execute(select(Project).where(Project.status == ProjectStatus.APPROVED)).scalars().all()
    )
    s = get_settings()
    yt = YouTubeClient(s)
    return render(
        request,
        "publishing.html",
        {
            "uploads": uploads,
            "approved": approved,
            "blockers": {p.id: upload_blockers(db, p) for p in approved},
            "youtube_configured": yt.configured(),
            "oauth_ready": bool(
                s.youtube_client_id and s.youtube_redirect_uri and s.youtube_token_encryption_key
            ),
            "publishing": s.section("publishing"),
            "channels": db.execute(select(Channel).where(Channel.enabled.is_(True)))
            .scalars()
            .all(),
        },
    )


@router.post("/publishing/{project_id}/upload")
def enqueue_upload(
    project_id: int, db: Session = Depends(get_db), _user: SessionData = Depends(require_csrf)
):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    blockers = upload_blockers(db, project)
    if blockers:
        return back("/publishing", " / ".join(blockers), error=True)
    job_manager.enqueue(db, "upload", project_id=project.id, max_attempts=1)
    return back("/publishing", "アップロードジョブを登録しました")


@router.get("/publishing/oauth/start")
def oauth_start(channel: str = "", _user: SessionData = Depends(current_session)):
    from app.providers.youtube import YouTubeClient, YouTubeNotConfiguredError

    known = {c["id"] for c in get_settings().channel_defs}
    if channel and channel not in known:
        return back("/publishing", "不明なチャンネルです", error=True)
    state = secrets.token_urlsafe(24)
    try:
        url = YouTubeClient().authorization_url(state)
    except YouTubeNotConfiguredError as exc:
        return back("/publishing", str(exc), error=True)
    resp = RedirectResponse(url, status_code=303)
    resp.set_cookie(
        STATE_COOKIE,
        f"{state}|{channel}",
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=get_settings().is_production,
    )
    return resp


@router.get("/publishing/oauth/callback")
def oauth_callback(
    request: Request,
    code: str = "",
    state: str = "",
    db: Session = Depends(get_db),
    user: SessionData = Depends(current_session),
):
    from app.providers.youtube import YouTubeAPIError, YouTubeClient, YouTubeNotConfiguredError

    expected, _, channel = request.cookies.get(STATE_COOKIE, "").partition("|")
    if not code or not expected or not hmac.compare_digest(expected, state):
        return back("/publishing", "OAuth state が一致しません", error=True)
    try:
        client = YouTubeClient(channel_id=channel or None)
        client.exchange_code(code)
        authorized = client.my_channel()
    except (YouTubeAPIError, YouTubeNotConfiguredError) as exc:
        return back("/publishing", str(exc), error=True)
    db.add(
        AuditLog(
            actor=user.username,
            action="youtube_authorized",
            target=f"youtube:{channel or 'default'}",
            detail={"youtube_channel_id": authorized.get("id")},
        )
    )
    resp = back(
        "/publishing",
        f"YouTube連携が完了しました（{authorized.get('id')}）。"
        "channels.yaml の youtube_channel_id と一致しているか確認してください。",
    )
    resp.delete_cookie(STATE_COOKIE)
    return resp
