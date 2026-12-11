"""Production modes.

FREE_ASSISTED (default)
    The operator does research / script writing with their own subscription AI
    (ChatGPT, Claude, Gemini apps ...) using prompts generated here, and pastes
    or uploads the results. The system never calls a paid API in this mode: it
    handles data, free assets, licences, local TTS, subtitles, editing,
    thumbnails, Shorts, QA and YouTube posting.
LOW_COST_AUTO
    Paid APIs allowed within the budget (default ¥10,000/month, ¥650/project,
    ¥2,000 infrastructure reserve, 12 projects/month), no AI video, assets
    shared between JA/EN, high-tier models limited, cache first, human
    approval required. Still requires PAID_API_ENABLED=true in .env.
FULL_AUTO
    Disabled initially. Selectable only when FULL_AUTO_ALLOWED=true is set in
    .env by the operator. Even then fact / copyright / quality / budget /
    channel checks are never skipped and human approval stays required while
    REQUIRE_HUMAN_APPROVAL=true.
"""

from __future__ import annotations

import os

from sqlalchemy.orm import Session

from app.models import AuditLog, SystemSetting

FREE_ASSISTED = "FREE_ASSISTED"
LOW_COST_AUTO = "LOW_COST_AUTO"
FULL_AUTO = "FULL_AUTO"
MODES = (FREE_ASSISTED, LOW_COST_AUTO, FULL_AUTO)
SETTING_KEY = "production_mode"

DESCRIPTIONS = {
    FREE_ASSISTED: "サブスクAI＋手動取り込み。有料APIは一切呼び出しません（既定）",
    LOW_COST_AUTO: "予算内で有料APIを利用（月¥10,000・企画¥650・AI動画なし・承認必須）",
    FULL_AUTO: "全自動（初期状態では無効。.env の FULL_AUTO_ALLOWED=true が必要）",
}

# Rules per mode (enforced in code, shown on the mode page).
RULES = {
    FREE_ASSISTED: {
        "paid_api": False,
        "ai_video": False,
        "auto_script": False,
        "auto_production": False,
        "approval_required": True,
    },
    LOW_COST_AUTO: {
        "paid_api": True,
        "ai_video": False,
        "auto_script": True,
        "auto_production": False,
        "approval_required": True,
        "monthly_budget_jpy": 10000,
        "project_budget_jpy": 650,
        "infrastructure_jpy": 2000,
        "monthly_projects": 12,
        "high_tier_calls_per_project": 1,
    },
    FULL_AUTO: {
        "paid_api": True,
        "ai_video": False,
        "auto_script": True,
        "auto_production": True,
        "approval_required": True,
    },
}


class ModeChangeError(ValueError):
    pass


def full_auto_allowed() -> bool:
    return os.environ.get("FULL_AUTO_ALLOWED", "").strip().lower() in {"1", "true", "yes", "on"}


def get_mode(session: Session) -> str:
    row = session.get(SystemSetting, SETTING_KEY)
    mode = row.value if row else FREE_ASSISTED
    if mode not in MODES:
        return FREE_ASSISTED
    if mode == FULL_AUTO and not full_auto_allowed():
        # the env permission was withdrawn: fall back to the safest mode
        return FREE_ASSISTED
    return mode


def set_mode(session: Session, mode: str, actor: str) -> str:
    if mode not in MODES:
        raise ModeChangeError(f"unknown mode {mode}")
    if mode == FULL_AUTO and not full_auto_allowed():
        raise ModeChangeError("FULL_AUTO は .env で FULL_AUTO_ALLOWED=true の設定が必要です")
    previous = get_mode(session)
    row = session.get(SystemSetting, SETTING_KEY)
    if row is None:
        session.add(SystemSetting(key=SETTING_KEY, value=mode, updated_by=actor))
    else:
        row.value = mode
        row.updated_by = actor
    session.add(
        AuditLog(
            actor=actor,
            action="production_mode",
            target=mode,
            detail={"previous": previous},
        )
    )
    return mode


def rule(session: Session, name: str) -> bool:
    return bool(RULES[get_mode(session)].get(name, False))
