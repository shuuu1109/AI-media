from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.dependencies import current_session, get_db, require_csrf
from app.models import AuditLog, Notification
from app.routers._common import back
from app.security import SessionData
from app.services import emergency, runtime_flags
from app.services.bootstrap import FEATURES
from app.web import render

router = APIRouter()


def _key_state(value: str) -> str:
    return "設定済み" if value else "未設定"


@router.get("/settings")
def settings_page(
    request: Request, db: Session = Depends(get_db), _user: SessionData = Depends(current_session)
):
    s = get_settings()
    audits = db.execute(select(AuditLog).order_by(AuditLog.id.desc()).limit(30)).scalars().all()
    return render(
        request,
        "settings.html",
        {
            "features": FEATURES,
            "keys": {
                "Gemini API": _key_state(s.gemini_api_key),
                "OpenAI API": _key_state(s.openai_api_key),
                "Anthropic API": _key_state(s.anthropic_api_key),
                "YouTube OAuth": _key_state(s.youtube_client_id),
                "通知Webhook": _key_state(s.notification_webhook_url),
            },
            "models": {
                "gemini": s.gemini_model or "-",
                "openai": s.openai_model or "-",
                "anthropic": s.anthropic_model or "-",
            },
            "limits": {
                "月間予算": s.monthly_budget_jpy,
                "固定インフラ予算": s.monthly_infrastructure_reserve_jpy,
                "日次上限": s.daily_budget_jpy,
                "企画上限": s.project_budget_jpy,
                "月間最大企画数": s.max_monthly_projects,
                "企画あたりLLM呼び出し": s.max_project_llm_calls,
                "企画あたり入力トークン": s.max_project_input_tokens,
                "企画あたり出力トークン": s.max_project_output_tokens,
            },
            "audits": audits,
            "env": s.app_env,
        },
    )


@router.post("/settings/flags")
def set_flags(
    flag: str = Form(...),
    value: str = Form(...),
    reason: str = Form(""),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    allowed = {runtime_flags.EMERGENCY_STOP, runtime_flags.PAID_API_ENABLED}
    if flag not in allowed:
        return back("/settings", "この設定は管理画面から変更できません", error=True)
    on = value == "on"
    if flag == runtime_flags.PAID_API_ENABLED and on and not get_settings().paid_api_enabled:
        return back("/settings", ".env の PAID_API_ENABLED=true が必要です", error=True)
    if flag == runtime_flags.EMERGENCY_STOP:
        if on:
            emergency.activate(db, user.username, reason)
            return back("/emergency", "緊急停止を有効にしました")
        emergency.deactivate(db, user.username)
        return back("/emergency", "緊急停止を解除しました")
    runtime_flags.set_flag(db, flag, on, user.username)
    db.add(AuditLog(actor=user.username, action=f"flag:{flag}", target=flag, detail={"value": on}))
    return back("/settings", f"{flag} を {'ON' if on else 'OFF'} にしました")


@router.post("/notifications/read")
def mark_read(db: Session = Depends(get_db), _user: SessionData = Depends(require_csrf)):
    for n in db.execute(select(Notification).where(Notification.read.is_(False))).scalars():
        n.read = True
    return back("/", "通知を既読にしました")
