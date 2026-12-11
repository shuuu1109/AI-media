from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.dependencies import current_session, get_db, require_csrf
from app.models import BudgetEntry, Claim, Job, OutputFile, Project, ProjectStatus
from app.routers._common import back
from app.schemas import ManualSource
from app.security import SessionData
from app.services import job_manager
from app.services.asset_manager import project_assets
from app.services.fact_checker import CLAIM_LABELS_JA, ClaimType, human_review
from app.services.research import add_manual_source
from app.services.script_generator import ScriptValidationError, apply_script, validate_script
from app.web import render

router = APIRouter()

RESUMABLE = [
    "research",
    "script",
    "localize",
    "fact_check",
    "plan_scenes",
    "collect_assets",
    "narrate",
    "render",
    "shorts",
    "quality_check",
]


@router.get("/projects")
def projects_page(
    request: Request,
    status: str | None = None,
    db: Session = Depends(get_db),
    _user: SessionData = Depends(current_session),
):
    q = select(Project).order_by(Project.id.desc())
    if status:
        q = q.where(Project.status == status)
    projects = db.execute(q.limit(200)).scalars().all()
    return render(
        request,
        "projects.html",
        {"projects": projects, "status": status, "statuses": ProjectStatus.ALL},
    )


@router.get("/projects/{project_id}")
def project_detail(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _user: SessionData = Depends(current_session),
):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    jobs = (
        db.execute(select(Job).where(Job.project_id == project_id).order_by(Job.id.desc()))
        .scalars()
        .all()
    )
    spend = (
        db.execute(
            select(BudgetEntry)
            .where(BudgetEntry.project_id == project_id)
            .order_by(BudgetEntry.id.desc())
        )
        .scalars()
        .all()
    )
    return render(
        request,
        "project_detail.html",
        {
            "p": project,
            "jobs": jobs,
            "spend": spend,
            "assets": project_assets(db, project),
            "claim_labels": {c.value: CLAIM_LABELS_JA[c] for c in ClaimType},
            "resumable": RESUMABLE,
            "settings": get_settings(),
        },
    )


@router.post("/projects/{project_id}/script")
def import_script(
    project_id: int,
    script_json: str = Form(...),
    db: Session = Depends(get_db),
    _user: SessionData = Depends(require_csrf),
):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    if len(script_json) > 300_000:
        return back(f"/projects/{project_id}", "台本JSONが大きすぎます", error=True)
    try:
        data = json.loads(script_json)
        if not isinstance(data, dict):
            raise ValueError("JSON object required")
        script = validate_script(data, {s.source_key for s in project.sources})
    except (ValueError, ScriptValidationError) as exc:
        return back(f"/projects/{project_id}", f"台本エラー: {exc}", error=True)
    apply_script(db, project, script, mock=False)
    project.script_en = {}
    job_manager.enqueue(db, "localize", project_id=project.id)
    return back(f"/projects/{project_id}", "台本をインポートしました。英語化→事実確認へ進みます。")


@router.post("/projects/{project_id}/sources")
def add_source(
    project_id: int,
    title: str = Form(...),
    url: str = Form(""),
    text: str = Form(...),
    publisher: str = Form(""),
    published: str = Form(""),
    db: Session = Depends(get_db),
    _user: SessionData = Depends(require_csrf),
):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    try:
        data = ManualSource(
            title=title,
            url=url or None,
            text=text,
            publisher=publisher or None,
            published=published or None,
        )
    except ValidationError as exc:
        return back(f"/projects/{project_id}", f"入力エラー: {exc.errors()[0]['msg']}", error=True)
    src = add_manual_source(
        db,
        project,
        title=data.title,
        url=str(data.url) if data.url else None,
        text=data.text,
        publisher=data.publisher,
        published=data.published,
    )
    return back(f"/projects/{project_id}", f"資料 {src.source_key} を追加しました")


@router.post("/projects/{project_id}/claims/{claim_id}/review")
def review_claim(
    project_id: int,
    claim_id: int,
    classification: str = Form(...),
    db: Session = Depends(get_db),
    user: SessionData = Depends(require_csrf),
):
    claim = db.get(Claim, claim_id)
    if claim is None or claim.project_id != project_id:
        raise HTTPException(404)
    try:
        human_review(db, claim, classification, user.username)
    except ValueError:
        return back(f"/projects/{project_id}", "分類が不正です", error=True)
    return back(f"/projects/{project_id}", f"{claim.claim_key} を更新しました")


@router.post("/projects/{project_id}/resume")
def resume(
    project_id: int,
    stage: str = Form(...),
    db: Session = Depends(get_db),
    _user: SessionData = Depends(require_csrf),
):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404)
    if stage not in RESUMABLE:
        return back(f"/projects/{project_id}", "不正な工程です", error=True)
    if project.status in {
        ProjectStatus.UPLOADING,
        ProjectStatus.SCHEDULED,
        ProjectStatus.PUBLISHED,
    }:
        return back(f"/projects/{project_id}", "公開処理後の企画は再実行できません", error=True)
    job_manager.enqueue(db, stage, project_id=project.id)
    project.error = None
    return back(f"/projects/{project_id}", f"工程「{stage}」から再開します")


@router.get("/projects/{project_id}/files/{output_id}")
def download(
    project_id: int,
    output_id: int,
    inline: int = 0,
    db: Session = Depends(get_db),
    _user: SessionData = Depends(current_session),
):
    out = db.get(OutputFile, output_id)
    if out is None or out.project_id != project_id:
        raise HTTPException(404)
    root = (get_settings().data_dir / "projects").resolve()
    path = Path(out.path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404)
    if inline:
        # inline + HTTP Range (Starlette) so iPhone Safari can play/seek previews
        return FileResponse(path)
    return FileResponse(path, filename=path.name)
