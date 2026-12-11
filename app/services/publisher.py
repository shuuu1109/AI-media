"""Human approval and YouTube upload / scheduled publishing.

Hard rules enforced in code (not only in the UI):
* mock data can never be approved or uploaded
* quality gate must pass before approval
* channels with publishing_allowed=false can never upload
* emergency stop blocks uploads
* the authorised YouTube channel must match the configured channel id
* the same rendered file (sha256) is never uploaded twice
* uploads are private; scheduled release uses publishAt
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Approval, AuditLog, Project, ProjectStatus, Upload, utcnow
from app.services import runtime_flags
from app.services.asset_manager import credits, project_assets
from app.services.fact_checker import CLAIM_LABELS_JA, ClaimType


class PublishBlockedError(RuntimeError):
    pass


def approval_blockers(project: Project, ai_disclosure_confirmed: bool = False) -> list[str]:
    reasons = []
    if project.contains_mock:
        reasons.append("Mock/デモデータを含む企画は承認できません")
    if project.status != ProjectStatus.AWAITING_APPROVAL:
        reasons.append(f"承認待ち状態ではありません（現在: {project.status_label}）")
    if not (project.quality_report or {}).get("passed"):
        reasons.append("品質チェックに合格していません")
    if not project.channel.publishing_allowed:
        reasons.append("このチャンネルは公開機能が無効です")
    if any(c.publication_blocked for c in project.claims):
        reasons.append("公開不可の主張が残っています")
    needs_disclosure = any(
        c["id"] == "ai_disclosure" and c["status"] == "warn"
        for c in (project.quality_report or {}).get("checks", [])
    )
    if needs_disclosure and not ai_disclosure_confirmed:
        reasons.append("AI生成素材の開示確認が必要です")
    return reasons


def approve(
    session: Session,
    project: Project,
    actor: str,
    comment: str = "",
    publish_at: datetime | None = None,
    ai_disclosure_confirmed: bool = False,
) -> None:
    blockers = approval_blockers(project, ai_disclosure_confirmed)
    if blockers:
        raise PublishBlockedError(" / ".join(blockers))
    if publish_at is not None:
        tz = ZoneInfo(get_settings().timezone)
        aware = publish_at if publish_at.tzinfo else publish_at.replace(tzinfo=tz)
        if aware <= datetime.now(tz):
            raise PublishBlockedError("公開予約日時は未来を指定してください")
        project.scheduled_publish_at = aware.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    project.status = ProjectStatus.APPROVED
    project.approved_by = actor
    project.approved_at = utcnow()
    meta = dict(project.video_metadata or {})
    meta["ai_disclosure_confirmed"] = bool(ai_disclosure_confirmed)
    project.video_metadata = meta
    session.add(Approval(project_id=project.id, action="approved", actor=actor, comment=comment))
    session.add(
        AuditLog(
            actor=actor,
            action="approve",
            target=f"project:{project.id}",
            detail={"publish_at": str(publish_at) if publish_at else None},
        )
    )


def reject(session: Session, project: Project, actor: str, comment: str) -> None:
    if project.status not in {
        ProjectStatus.AWAITING_APPROVAL,
        ProjectStatus.APPROVED,
        ProjectStatus.ON_HOLD,
    }:
        raise PublishBlockedError("この状態では差し戻しできません")
    project.status = ProjectStatus.REJECTED
    session.add(Approval(project_id=project.id, action="rejected", actor=actor, comment=comment))
    session.add(
        AuditLog(
            actor=actor,
            action="reject",
            target=f"project:{project.id}",
            detail={"comment": comment[:500]},
        )
    )


def build_description(session: Session, project: Project, language: str) -> str:
    meta = (project.video_metadata or {}).get(language) or {}
    parts = [str(meta.get("description", "")).strip()]
    head = "出典" if language == "ja" else "Sources"
    lines = []
    for s in project.sources:
        bits = [s.title]
        if s.publisher:
            bits.append(s.publisher)
        if s.published:
            bits.append(str(s.published)[:4])
        lines.append(f"- [{s.source_key}] " + ", ".join(bits) + (f" {s.url}" if s.url else ""))
    if lines:
        parts.append(f"■ {head}\n" + "\n".join(lines))
    credit_lines = credits(session, project)
    if credit_lines:
        parts.append(
            ("■ 画像クレジット\n" if language == "ja" else "■ Image credits\n")
            + "\n".join(f"- {c}" for c in credit_lines)
        )
    used = {c.classification for c in project.claims}
    if used - {ClaimType.VERIFIED_FACT.value}:
        if language == "ja":
            labels = "・".join(CLAIM_LABELS_JA[ClaimType(c)] for c in sorted(used))
            parts.append(f"■ 本動画では「{labels}」を区別して表示しています。")
        else:
            parts.append(
                "■ This video labels verified facts, theories, hypotheses and traditions separately."
            )
    if any(a.ai_generated for a in project_assets(session, project)):
        parts.append(
            "■ 一部の映像はAIによる再現イメージです。"
            if language == "ja"
            else "■ Some visuals are AI-generated reconstructions, not real evidence."
        )
    narr = ((project.scene_plan or {}).get("narration") or {}).get(language) or {}
    if narr.get("engine") == "piper":
        parts.append(
            "■ ナレーションは合成音声です。"
            if language == "ja"
            else "■ Narration uses a synthetic voice."
        )
    return "\n\n".join(p for p in parts if p)[:5000]


def upload_blockers(session: Session, project: Project) -> list[str]:
    reasons = []
    settings = get_settings()
    if runtime_flags.emergency_stop_active(session):
        reasons.append("緊急停止中です")
    if project.contains_mock:
        reasons.append("Mockデータを含む企画はアップロードできません")
    if project.status not in {ProjectStatus.APPROVED, ProjectStatus.UPLOADING}:
        reasons.append("承認されていません")
    if settings.require_human_approval and not project.approved_by:
        reasons.append("人間による承認記録がありません")
    if not project.channel.publishing_allowed:
        reasons.append("このチャンネルは公開機能が無効です")
    if not (project.quality_report or {}).get("passed"):
        reasons.append("品質チェック未合格です")
    return reasons


def upload_project(session: Session, project: Project, client: Any = None) -> list[Upload]:
    settings = get_settings()
    blockers = upload_blockers(session, project)
    if blockers:
        raise PublishBlockedError(" / ".join(blockers))
    pub = settings.section("publishing")
    if client is None:
        from app.providers.youtube import YouTubeClient

        client = YouTubeClient(settings)
    if pub.get("require_channel_identity_check", True):
        expected = project.channel.youtube_channel_id
        if not expected:
            raise PublishBlockedError("channels.yaml に youtube_channel_id を設定してください")
        actual = client.my_channel().get("id")
        if actual != expected:
            raise PublishBlockedError(
                f"認証中のチャンネル({actual})が設定({expected})と一致しません"
            )

    privacy = str(pub.get("default_privacy_status", "private"))
    if privacy == "public" and not pub.get("allow_public_upload", False):
        privacy = "private"
    publish_at = project.scheduled_publish_at
    if publish_at is not None:
        privacy = "private"
    contains_synthetic = any(a.ai_generated for a in project_assets(session, project))

    project.status = ProjectStatus.UPLOADING
    session.flush()
    uploads: list[Upload] = []
    for lang in settings.languages:
        meta = (project.video_metadata or {}).get(lang) or {}
        outputs = [o for o in project.outputs if o.language == lang]
        thumb = next((o for o in outputs if o.kind == "thumbnail"), None)
        subs = next((o for o in outputs if o.kind == "subtitle"), None)
        for out in [o for o in outputs if o.kind in {"video", "shorts"}]:
            dup = session.execute(
                select(Upload).where(Upload.file_sha256 == out.sha256)
            ).scalar_one_or_none()
            already_uploaded = dup is not None and dup.status in {"uploaded", "scheduled"}
            if already_uploaded and pub.get("prevent_duplicate_upload", True):
                uploads.append(dup)
                continue
            kind = "long" if out.kind == "video" else "shorts"
            title = str(meta.get("title", project.title))
            if kind == "shorts":
                title = f"{title[:90]} #Shorts"
            resource = client.build_video_resource(
                title=title,
                description=build_description(session, project, lang),
                tags=list(meta.get("tags", [])),
                category_id=str(pub.get("default_category_id", "27")),
                language=lang,
                privacy_status=privacy,
                publish_at=publish_at,
                contains_synthetic_media=contains_synthetic,
            )
            record = dup or Upload(
                project_id=project.id, language=lang, kind=kind, file_sha256=out.sha256
            )
            record.privacy_status = privacy
            record.publish_at = publish_at
            record.title = title[:300]
            record.status = "uploading"
            record.error = None
            session.add(record)
            session.flush()
            try:
                video_id = client.upload_video(Path(out.path), resource)
                record.youtube_video_id = video_id
                record.status = "scheduled" if publish_at else "uploaded"
                if kind == "long" and thumb:
                    client.set_thumbnail(video_id, Path(thumb.path))
                if kind == "long" and subs:
                    client.upload_caption(
                        video_id, Path(subs.path), lang, "日本語" if lang == "ja" else "English"
                    )
            except Exception as exc:
                record.status = "failed"
                record.error = str(exc)[:2000]
                project.status = ProjectStatus.FAILED
                project.error = f"upload failed: {exc}"
                session.flush()
                raise
            uploads.append(record)
    project.status = ProjectStatus.SCHEDULED if publish_at else ProjectStatus.PUBLISHED
    session.add(
        AuditLog(
            actor="worker",
            action="upload",
            target=f"project:{project.id}",
            detail={"uploads": [u.youtube_video_id for u in uploads]},
        )
    )
    session.flush()
    return uploads
