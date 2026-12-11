"""Assisted-production screens: production mode, subscription-AI prompts and imports,
manual assets, narration voices, usage/token history and the emergency stop."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.dependencies import current_session, get_db, require_csrf
from app.models import Asset, AuditLog, BudgetEntry, CacheEvent, Project, Upload
from app.routers._common import back
from app.security import SessionData
from app.services import job_manager, production_mode, runtime_flags, usage, youtube_quota
from app.services.asset_policy import (
    CATEGORY_LABELS,
    PRIORITY,
    AssetUploadError,
    assign_to_scene,
    upload_asset,
)
from app.services.budget_manager import BudgetService
from app.services.cache import cache_stats
from app.services.manual_import import (
    ImportFormatError,
    decode_upload,
    import_script_en,
    import_script_ja,
    import_sources,
)
from app.services.narration import NarrationUnavailableError, preview
from app.services.prompt_builder import build_all
from app.services.publisher import PublishBlockedError, cancel_scheduled, scheduled_uploads
from app.services.voice_settings import (
    VoiceConfigError,
    all_voices,
    confirm_terms,
    get_voice,
    revoke_terms,
    set_voice,
)
from app.web import render

router = APIRouter()


# ---------------------------------------------------------------------------
# production mode
# ---------------------------------------------------------------------------
@router.get("/mode")
def mode_page(
    request: Request, db: Session = Depends(get_db), _u: SessionData = Depends(current_session)
):
    return render(
        request,
        "mode.html",
        {
            "mode": production_mode.get_mode(db),
            "modes": production_mode.MODES,
            "descriptions": production_mode.DESCRIPTIONS,
            "rules": production_mode.RULES,
            "full_auto_allowed": production_mode.full_auto_allowed(),
            "auto_production": runtime_flags.get_text(db, runtime_flags.AUTO_PRODUCTION_ENABLED),
        },
    )


@router.post("/mode")
def mode_set(
    mode: str = Form(...), db: Session = Depends(get_db), user: SessionData = Depends(require_csrf)
):
    try:
        production_mode.set_mode(db, mode, user.username)
    except production_mode.ModeChangeError as exc:
        return back("/mode", str(exc), error=True)
    return back("/mode", f"制作モードを {mode} にしました")


@router.post("/mode/auto-production")
def auto_production_set(
    value: str = Form(...), db: Session = Depends(get_db), user: SessionData = Depends(require_csrf)
):
    on = value == "on"
    if on and not production_mode.rule(db, "auto_production"):
        return back("/mode", "自動制作は FULL_AUTO モードでのみ有効にできます", error=True)
    runtime_flags.set_flag(db, runtime_flags.AUTO_PRODUCTION_ENABLED, on, user.username)
    db.add(AuditLog(actor=user.username, action="auto_production", detail={"value": on}))
    return back("/mode", f"自動制作を {'ON' if on else 'OFF'} にしました")


# ---------------------------------------------------------------------------
# subscription AI prompts + imports
# ---------------------------------------------------------------------------
def _project(db: Session, project_id: int) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    return project


@router.get("/projects/{project_id}/prompts")
def prompts_page(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _u: SessionData = Depends(current_session),
):
    project = _project(db, project_id)
    return render(request, "prompts.html", {"p": project, "prompts": build_all(project)})


@router.post("/projects/{project_id}/import")
async def import_content(
    project_id: int,
    kind: str = Form(...),
    fmt: str = Form("auto"),
    text: str = Form(""),
    file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    project = _project(db, project_id)
    url = f"/projects/{project_id}/prompts"
    if project.status in {"uploading", "scheduled", "published"}:
        return back(url, "公開処理後の企画には取り込めません", error=True)
    try:
        if file is not None and file.filename:
            data = await file.read(1_000_001)
            text, fmt = decode_upload(file.filename, data)
        if kind == "script_ja":
            import_script_ja(db, project, text, fmt)
            nxt, msg = (
                "localize",
                "日本語台本を取り込みました。英語台本の取り込み／英語化へ進みます。",
            )
        elif kind == "script_en":
            import_script_en(db, project, text, fmt)
            nxt, msg = "fact_check", "英語台本を取り込みました。事実確認へ進みます。"
        elif kind == "sources":
            added = import_sources(db, project, text, fmt)
            nxt, msg = None, f"資料を{len(added)}件追加しました"
        else:
            return back(url, "取り込み種別が不正です", error=True)
    except ImportFormatError as exc:
        return back(url, str(exc), error=True)
    db.add(AuditLog(actor=user.username, action=f"import:{kind}", target=f"project:{project.id}"))
    if nxt:
        project.error = None
        job_manager.enqueue(db, nxt, project_id=project.id)
    return back(url, msg)


# ---------------------------------------------------------------------------
# assets
# ---------------------------------------------------------------------------
@router.get("/assets")
def assets_page(
    request: Request,
    project_id: int | None = None,
    db: Session = Depends(get_db),
    _u: SessionData = Depends(current_session),
):
    assets = db.execute(select(Asset).order_by(Asset.id.desc()).limit(200)).scalars().all()
    project = db.get(Project, project_id) if project_id else None
    return render(
        request,
        "assets.html",
        {
            "assets": sorted(assets, key=lambda a: (PRIORITY.get(a.category, 99), -a.id)),
            "categories": CATEGORY_LABELS,
            "project": project,
            "scenes": (project.scene_plan or {}).get("scenes", []) if project else [],
        },
    )


@router.post("/assets/upload")
async def assets_upload(
    file: UploadFile = File(...),
    category: str = Form(...),
    title: str = Form(""),
    license_name: str = Form(""),
    license_url: str = Form(""),
    source_url: str = Form(""),
    creator: str = Form(""),
    ai_tool: str = Form(""),
    ai_terms_confirmed: str = Form(""),
    project_id: str = Form(""),
    scene_id: str = Form(""),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    url = f"/assets?project_id={project_id}" if project_id else "/assets"
    data = await file.read(21 * 1024 * 1024)
    try:
        res = upload_asset(
            db,
            data,
            filename=file.filename or "upload",
            category=category,
            actor=user.username,
            title=title,
            license_name=license_name,
            license_url=license_url,
            source_url=source_url,
            creator=creator,
            ai_tool=ai_tool,
            ai_terms_confirmed=ai_terms_confirmed == "on",
        )
        if project_id and scene_id:
            assign_to_scene(db, _project(db, int(project_id)), scene_id, res.asset.asset_id)
    except AssetUploadError as exc:
        return back(url, str(exc), error=True)
    db.add(AuditLog(actor=user.username, action="asset_upload", target=res.asset.asset_id,
                    detail={"category": category, "duplicate": res.duplicate}))  # fmt: skip
    note = "（同じ画像が登録済みのため既存素材を使用）" if res.duplicate else ""
    status = "" if res.asset.publication_allowed else " ※公開不可: " + res.asset.license_notes
    return back(url, f"素材 {res.asset.asset_id} を登録しました{note}{status}")


@router.post("/projects/{project_id}/assets/assign")
def assets_assign(
    project_id: int,
    scene_id: str = Form(...),
    asset_id: str = Form(...),
    db: Session = Depends(get_db),
    _u: SessionData = Depends(require_csrf),
):
    try:
        assign_to_scene(db, _project(db, project_id), scene_id, asset_id)
    except AssetUploadError as exc:
        return back(f"/assets?project_id={project_id}", str(exc), error=True)
    return back(
        f"/assets?project_id={project_id}",
        f"{scene_id} に {asset_id} を割り当てました（日英共通）。工程「narrate」以降を再実行してください。",
    )


@router.get("/assets/{asset_id}/file")
def asset_file(
    asset_id: str, db: Session = Depends(get_db), _u: SessionData = Depends(current_session)
):
    asset = db.execute(select(Asset).where(Asset.asset_id == asset_id)).scalar_one_or_none()
    if asset is None or not asset.local_path:
        raise HTTPException(404)
    path = Path(asset.local_path).resolve()
    if not path.is_relative_to(get_settings().data_dir.resolve()) or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


# ---------------------------------------------------------------------------
# voices
# ---------------------------------------------------------------------------
@router.get("/voices")
def voices_page(
    request: Request, db: Session = Depends(get_db), _u: SessionData = Depends(current_session)
):
    s = get_settings()
    current = {lang: get_voice(db, lang) for lang in s.languages}
    return render(request, "voices.html", {"current": current, "voices": all_voices(db)})


@router.post("/voices/terms")
def voices_terms(
    engine: str = Form(...),
    voice: str = Form(...),
    action: str = Form("confirm"),
    commercial_ok: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    try:
        if action == "revoke":
            revoke_terms(db, engine, voice, user.username)
            return back("/voices", "確認記録を取り消しました")
        confirm_terms(db, engine, voice, user.username, commercial_ok == "on", note)
    except VoiceConfigError as exc:
        return back("/voices", str(exc), error=True)
    return back("/voices", f"{engine}:{voice} の利用規約を確認済みとして記録しました")


@router.post("/voices/{language}")
def voices_set(
    language: str,
    engine: str = Form(...),
    voice: str = Form(...),
    speed: float = Form(1.0),
    volume: float = Form(1.0),
    pitch: float = Form(0.0),
    pause: float = Form(0.4),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    if language not in get_settings().languages:
        raise HTTPException(404)
    try:
        set_voice(db, language, {"engine": engine, "voice": voice, "speed": speed,
                                 "volume": volume, "pitch": pitch, "pause": pause}, user.username)  # fmt: skip
    except VoiceConfigError as exc:
        return back("/voices", str(exc), error=True)
    return back("/voices", f"{language} のナレーション設定を保存しました")


@router.post("/voices/{language}/preview")
def voices_preview(
    language: str,
    text: str = Form(...),
    db: Session = Depends(get_db),
    _u: SessionData = Depends(require_csrf),
):
    if language not in get_settings().languages:
        raise HTTPException(404)
    try:
        path = preview(db, language, text)
    except NarrationUnavailableError as exc:
        return back("/voices", str(exc), error=True)
    return back(f"/voices?preview={path.stem}&lang={language}", "試聴音声を生成しました")


@router.get("/voices/preview/{name}")
def voices_preview_file(name: str, _u: SessionData = Depends(current_session)):
    if not name.isalnum():
        raise HTTPException(404)
    path = get_settings().data_dir / "cache" / "audio" / f"{name}.wav"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="audio/wav")


# ---------------------------------------------------------------------------
# usage / API history / tokens
# ---------------------------------------------------------------------------
@router.get("/usage")
def usage_page(
    request: Request, db: Session = Depends(get_db), _u: SessionData = Depends(current_session)
):
    entries = (
        db.execute(select(BudgetEntry).order_by(BudgetEntry.id.desc()).limit(100)).scalars().all()
    )
    projects = db.execute(select(Project).order_by(Project.id.desc()).limit(30)).scalars().all()
    cache_rows = (
        db.execute(select(CacheEvent).order_by(CacheEvent.id.desc()).limit(20)).scalars().all()
    )
    return render(
        request,
        "usage.html",
        {
            "entries": entries,
            "projects": projects,
            "usage": usage.monthly_summary(db),
            "quota": youtube_quota.summary(db),
            "cache": cache_stats(db),
            "cache_rows": cache_rows,
            "budget": BudgetService().summary(db),
            "settings": get_settings(),
            "mode": production_mode.get_mode(db),
        },
    )


# ---------------------------------------------------------------------------
# emergency stop
# ---------------------------------------------------------------------------
@router.get("/emergency")
def emergency_page(
    request: Request, db: Session = Depends(get_db), _u: SessionData = Depends(current_session)
):
    audits = (
        db.execute(
            select(AuditLog)
            .where(
                AuditLog.action.in_(["emergency_stop_on", "emergency_stop_off", "cancel_schedule"])
            )
            .order_by(AuditLog.id.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    return render(
        request,
        "emergency.html",
        {
            "scheduled": scheduled_uploads(db),
            "reason": runtime_flags.emergency_reason(db),
            "audits": audits,
            "running": job_manager.counts(db).get("running", 0),
        },
    )


@router.post("/emergency/uploads/{upload_id}/cancel")
def emergency_cancel_schedule(
    upload_id: int, db: Session = Depends(get_db), user: SessionData = Depends(require_csrf)
):
    upload = db.get(Upload, upload_id)
    if upload is None:
        raise HTTPException(404)
    try:
        cancel_scheduled(db, upload, user.username)
    except (PublishBlockedError, youtube_quota.QuotaExceededError) as exc:
        return back("/emergency", str(exc), error=True)
    except Exception as exc:  # noqa: BLE001 - surface YouTube/API errors to the operator
        return back("/emergency", f"YouTube側の予約取消に失敗: {exc}", error=True)
    return back(
        "/emergency", f"動画 {upload.youtube_video_id} の公開予約を取り消しました（非公開のまま）"
    )
