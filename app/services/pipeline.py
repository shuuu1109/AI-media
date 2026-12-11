"""Production pipeline: one job per stage, chained through the job queue.

research -> script -> localize -> fact_check -> plan_scenes -> collect_assets
-> narrate -> render -> shorts -> quality_check -> (human approval) -> upload

Fact checking runs on the claims the script actually makes (Japanese and any
new English context), so only claims that will be published are checked and
tokens are not spent on unused material. Stages never loop back on their own:
when a stage cannot pass (blocked claims, budget, missing provider) the
project goes ON_HOLD / the job is BLOCKED and the operator decides.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import session_scope
from app.models import Channel, Job, Project, ProjectStatus, Topic
from app.providers.base import ProviderError
from app.services import job_manager, production_mode, runtime_flags
from app.services.ai_gateway import AIOutputError, AIUnavailableError, ProjectLimitExceededError
from app.services.analytics import fetch_for_uploads
from app.services.asset_manager import collect_assets
from app.services.asset_policy import AIImageLimitError
from app.services.budget_manager import (
    BudgetExceededError,
    PaidAPIUnavailableError,
    UnknownPricingError,
)
from app.services.competitor_research import refresh_competitor
from app.services.discovery import discover_topics
from app.services.fact_checker import run_fact_check
from app.services.localization import LocalizationError, localize_to_english
from app.services.narration import NarrationUnavailableError, generate_narration
from app.services.notification import notify
from app.services.publisher import PublishBlockedError, upload_project
from app.services.quality_checker import run_quality_check
from app.services.renderer import RenderCancelledError, RenderError, render_long_video
from app.services.research import collect_research
from app.services.scene_planner import plan_scenes
from app.services.script_generator import ScriptValidationError, generate_script
from app.services.shorts import make_shorts
from app.services.subtitles import generate_subtitles
from app.services.thumbnail import make_thumbnail
from app.services.topic_scoring import suggest_style
from app.services.youtube_quota import QuotaExceededError

log = logging.getLogger(__name__)

NEXT_STAGE = {
    "research": "script",
    "script": "localize",
    "localize": "fact_check",
    "fact_check": "plan_scenes",
    "plan_scenes": "collect_assets",
    "collect_assets": "narrate",
    "narrate": "render",
    "render": "shorts",
    "shorts": "quality_check",
}
STAGE_STATUS = {
    "research": ProjectStatus.RESEARCHING,
    "script": ProjectStatus.SCRIPTING,
    "localize": ProjectStatus.LOCALIZING,
    "fact_check": ProjectStatus.FACT_CHECKING,
    "plan_scenes": ProjectStatus.PLANNING,
    "collect_assets": ProjectStatus.COLLECTING_ASSETS,
    "narrate": ProjectStatus.NARRATING,
    "render": ProjectStatus.RENDERING,
    "shorts": ProjectStatus.RENDERING,
    "quality_check": ProjectStatus.QUALITY_CHECK,
    "upload": ProjectStatus.UPLOADING,
}

# Errors that need an operator decision (no automatic retry).
BLOCKING_ERRORS = (
    BudgetExceededError,
    PaidAPIUnavailableError,
    UnknownPricingError,
    ProjectLimitExceededError,
    AIUnavailableError,
    NarrationUnavailableError,
    PublishBlockedError,
    ScriptValidationError,
    LocalizationError,
    PermissionError,
    QuotaExceededError,
    AIImageLimitError,
)
RETRYABLE_ERRORS = (httpx.TransportError,)


class MonthlyProjectLimitError(RuntimeError):
    pass


def month_key() -> str:
    return datetime.now(ZoneInfo(get_settings().timezone)).strftime("%Y-%m")


def projects_this_month(session: Session) -> int:
    return int(
        session.execute(
            select(func.count()).select_from(Project).where(Project.month_key == month_key())
        ).scalar_one()
    )


def create_project(
    session: Session, topic: Topic, style: str | None = None, start: bool = True
) -> Project:
    settings = get_settings()
    if projects_this_month(session) >= settings.max_monthly_projects:
        raise MonthlyProjectLimitError(
            f"今月の企画数上限 ({settings.max_monthly_projects}) に達しています"
        )
    ch = session.get(Channel, topic.channel_id)
    if ch is None or not ch.enabled:
        raise PermissionError("チャンネルが無効です")
    allowed = list((ch.config or {}).get("styles") or ["documentary"])
    chosen = style if style in allowed else suggest_style(topic.title, topic.summary, allowed)
    project = Project(
        channel_id=topic.channel_id,
        topic_id=topic.id,
        title=topic.title,
        style=chosen,
        month_key=month_key(),
        contains_mock=topic.contains_mock,
    )
    session.add(project)
    topic.status = "selected"
    session.flush()
    if start:
        job_manager.enqueue(session, "research", project_id=project.id)
    return project


# ---------------------------------------------------------------------------
# stage implementations
# ---------------------------------------------------------------------------


def _stage_research(session: Session, project: Project, job: Job) -> dict[str, Any]:
    sources = collect_research(session, project)
    return {"sources": len(sources)}


def _await_input(project: Project, what: str) -> dict[str, Any]:
    project.status = ProjectStatus.AWAITING_INPUT
    project.error = (
        f"{what}の手動取り込み待ちです（FREE_ASSISTEDモード）。"
        "企画詳細の「サブスクAI用プロンプト」をコピーしてAIアプリで作成し、結果を取り込んでください。"
    )
    return {"awaiting_input": what, "halt": True}


def _stage_script(session: Session, project: Project, job: Job) -> dict[str, Any]:
    if job.payload.get("manual"):
        return {"manual": True}
    settings = get_settings()
    if not settings.mock_mode and not production_mode.rule(session, "auto_script"):
        if (project.script or {}).get("sections"):
            return {"manual": True, "existing": True}
        return _await_input(project, "日本語台本")
    script = generate_script(session, project)
    return {"sections": len(script["sections"]), "claims": len(script["claims"])}


def _stage_localize(session: Session, project: Project, job: Job) -> dict[str, Any]:
    settings = get_settings()
    if "en" not in settings.languages:
        return {"skipped": True}
    if project.script_en and (project.script_en or {}).get("imported"):
        return {"manual": True, "sections": len(project.script_en.get("sections", []))}
    if not settings.mock_mode and not production_mode.rule(session, "auto_script"):
        return _await_input(project, "英語台本")
    en = localize_to_english(session, project)
    return {"sections": len(en["sections"])}


def _stage_fact_check(session: Session, project: Project, job: Job) -> dict[str, Any]:
    result = run_fact_check(session, project)
    if not result["passed"]:
        project.status = ProjectStatus.ON_HOLD
        project.error = (
            f"事実確認で公開不可の主張が{result['blocked']}件あります。"
            "主張の修正・資料追加・人間レビュー後に再チェックしてください。"
        )
        notify(session, f"公開保留: {project.title}", project.error, level="warning")
        result["halt"] = True
    return result


def _stage_plan(session: Session, project: Project, job: Job) -> dict[str, Any]:
    plan = plan_scenes(session, project)
    return {"scenes": len(plan["scenes"])}


def _stage_assets(session: Session, project: Project, job: Job) -> dict[str, Any]:
    mapping = collect_assets(session, project)
    return {"scenes_with_assets": len(mapping)}


def _stage_narrate(session: Session, project: Project, job: Job) -> dict[str, Any]:
    out = {}
    for lang in get_settings().languages:
        narr = generate_narration(session, project, lang)
        generate_subtitles(session, project, lang)
        session.commit()
        out[lang] = narr["total"]
    return {"durations": out}


def _stage_render(session: Session, project: Project, job: Job) -> dict[str, Any]:
    out = {}
    for lang in get_settings().languages:
        video = render_long_video(
            session, project, lang, should_stop=lambda: job_manager.stop_requested(job.id)
        )
        make_thumbnail(session, project, lang)
        session.commit()
        out[lang] = video.duration_seconds
    return {"videos": out}


def _stage_shorts(session: Session, project: Project, job: Job) -> dict[str, Any]:
    count = 0
    for lang in get_settings().languages:
        count += len(make_shorts(session, project, lang))
        session.commit()
    return {"shorts": count}


def _stage_quality(session: Session, project: Project, job: Job) -> dict[str, Any]:
    report = run_quality_check(session, project)
    if report["passed"]:
        project.status = ProjectStatus.AWAITING_APPROVAL
        notify(session, f"承認待ち: {project.title}", "品質チェックに合格しました。", level="info")
    else:
        project.status = ProjectStatus.ON_HOLD
        failed = [c["label"] for c in report["checks"] if c["status"] == "fail"]
        project.error = "品質チェック不合格: " + ", ".join(failed)
        notify(session, f"品質チェック不合格: {project.title}", project.error, level="warning")
    return {"passed": report["passed"], "halt": True}


def _stage_upload(session: Session, project: Project, job: Job) -> dict[str, Any]:
    uploads = upload_project(session, project)
    notify(
        session,
        f"アップロード完了: {project.title}",
        ", ".join(u.youtube_video_id or "-" for u in uploads),
    )
    return {"uploads": [u.youtube_video_id for u in uploads], "halt": True}


PROJECT_STAGES: dict[str, Callable[[Session, Project, Job], dict[str, Any]]] = {
    "research": _stage_research,
    "script": _stage_script,
    "localize": _stage_localize,
    "fact_check": _stage_fact_check,
    "plan_scenes": _stage_plan,
    "collect_assets": _stage_assets,
    "narrate": _stage_narrate,
    "render": _stage_render,
    "shorts": _stage_shorts,
    "quality_check": _stage_quality,
    "upload": _stage_upload,
}


def _run_channel_job(session: Session, job: Job) -> dict[str, Any]:
    if job.job_type == "discover":
        topics = discover_topics(session, job.channel_id or "", int(job.payload.get("limit", 10)))
        return {"topics": len(topics)}
    if job.job_type == "analytics":
        return {"rows": fetch_for_uploads(session, int(job.payload.get("days", 7)))}
    if job.job_type == "competitor":
        comp = refresh_competitor(session, job.channel_id or "", job.payload["youtube_channel_id"])
        return {"competitor": comp.title}
    raise ValueError(f"unknown job type {job.job_type}")


def execute_job(job: Job) -> dict[str, Any]:
    """Run one claimed job. Returns the job result; raises on failure."""
    with session_scope() as session:
        if job.job_type not in PROJECT_STAGES:
            return _run_channel_job(session, job)
        project = session.get(Project, job.project_id)
        if project is None:
            raise LookupError("project not found")
        if project.status in {ProjectStatus.REJECTED}:
            return {"skipped": "project rejected"}
        project.status = STAGE_STATUS.get(job.job_type, project.status)
        project.error = None
        # Release the SQLite write lock before long-running work / AI calls.
        session.commit()
        result = PROJECT_STAGES[job.job_type](session, project, job)
        nxt = NEXT_STAGE.get(job.job_type)
        if nxt and not result.get("halt"):
            job_manager.enqueue(session, nxt, project_id=project.id)
        return result


def handle_failure(job: Job, exc: Exception) -> None:
    if isinstance(exc, RenderCancelledError):
        job_manager.mark_cancelled(job.id, str(exc))
        with session_scope() as session:
            project = session.get(Project, job.project_id) if job.project_id else None
            if project is not None:
                project.status = ProjectStatus.ON_HOLD
                project.error = (
                    "停止要求によりレンダリングを中断しました（工程「render」から再開できます）"
                )
        return
    blocked = isinstance(exc, BLOCKING_ERRORS)
    retryable = isinstance(exc, RETRYABLE_ERRORS) or (
        isinstance(exc, ProviderError) and not exc.billing_unknown
    )
    if isinstance(exc, OperationalError) and "locked" in str(exc):
        retryable = True
    if isinstance(exc, AIOutputError):
        retryable = False
    message = f"{type(exc).__name__}: {exc}"
    updated = job_manager.fail(job.id, message, retryable=retryable, blocked=blocked)
    final = updated is not None and updated.status != "queued"
    with session_scope() as session:
        if job.project_id and final:
            project = session.get(Project, job.project_id)
            if project is not None:
                project.status = ProjectStatus.ON_HOLD if blocked else ProjectStatus.FAILED
                project.error = message[:4000]
        if final:
            notify(
                session,
                f"ジョブ{'停止' if blocked else '失敗'}: {job.job_type} #{job.id}",
                message,
                level="warning" if blocked else "error",
            )


def run_one(worker_id: str = "worker") -> Job | None:
    job = job_manager.claim_next(worker_id)
    if job is None:
        return None
    try:
        result = execute_job(job)
    except (RenderError, Exception) as exc:  # noqa: BLE001 - every failure is recorded
        log.exception("job %s failed", job.id)
        handle_failure(job, exc)
        return job
    job_manager.complete(job.id, result)
    return job


def run_until_idle(worker_id: str = "worker", max_jobs: int = 100) -> int:
    done = 0
    while done < max_jobs:
        with session_scope() as session:
            if runtime_flags.emergency_stop_active(session):
                break
        if run_one(worker_id) is None:
            break
        done += 1
    return done
