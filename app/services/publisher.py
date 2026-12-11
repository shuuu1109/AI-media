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
from app.providers.tts import voice_entry
from app.services import runtime_flags
from app.services import youtube_quota as quota
from app.services.asset_manager import credits, project_assets
from app.services.cache import sha256_file
from app.services.fact_checker import CLAIM_LABELS_JA, ClaimType


class PublishBlockedError(RuntimeError):
    pass


def _file_key(o: Any) -> str:
    return f"{o.kind}:{o.language}:{(o.meta or {}).get('index', '')}"


def approved_file_hashes(project: Project) -> dict[str, str]:
    """sha256 of every deliverable, recorded at approval time."""
    return {
        _file_key(o): o.sha256
        for o in project.outputs
        if o.kind in {"video", "shorts", "thumbnail", "subtitle"}
    }


def verify_approved_files(session: Session, project: Project) -> list[str]:
    """Re-hash the files on disk and compare them with the hashes recorded when the
    project was approved. Any difference means the operator approved something else."""
    approval = (
        session.execute(
            select(Approval)
            .where(Approval.project_id == project.id, Approval.action == "approved")
            .order_by(Approval.id.desc())
        )
        .scalars()
        .first()
    )
    if approval is None or not approval.file_hashes:
        return ["承認時のファイル記録がありません。再承認してください"]
    problems = []
    current = approved_file_hashes(project)
    if set(current) != set(approval.file_hashes):
        problems.append("承認後に成果物の構成が変わっています")
    for o in project.outputs:
        key = _file_key(o)
        if key not in approval.file_hashes:
            continue
        path = Path(o.path)
        if not path.exists():
            problems.append(f"{key}: ファイルがありません")
        elif sha256_file(path) != approval.file_hashes[key]:
            problems.append(f"{key}: 承認後にファイルが変更されています")
    return problems


def revoke_approval(session: Session, project: Project, reason: str, actor: str = "system") -> None:
    project.status = ProjectStatus.ON_HOLD
    project.approved_by = None
    project.approved_at = None
    project.error = f"承認を取り消しました: {reason}"
    session.add(Approval(project_id=project.id, action="revoked", actor=actor, comment=reason))
    session.add(
        AuditLog(actor=actor, action="revoke_approval", target=f"project:{project.id}",
                 detail={"reason": reason[:500]})
    )  # fmt: skip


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
    session.add(
        Approval(
            project_id=project.id,
            action="approved",
            actor=actor,
            comment=comment,
            file_hashes=approved_file_hashes(project),
        )
    )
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
    if narr.get("engine") and narr.get("engine") != "silence":
        parts.append(
            "■ ナレーションは合成音声です。"
            if language == "ja"
            else "■ Narration uses a synthetic voice."
        )
        credit = voice_entry(str(narr["engine"]), str(narr.get("voice", ""))).get("credit")
        if credit:
            parts.append(("■ 音声: " if language == "ja" else "■ Voice: ") + str(credit))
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

        client = YouTubeClient(settings, channel_id=project.channel_id)
    file_problems = verify_approved_files(session, project)
    if file_problems:
        revoke_approval(session, project, " / ".join(file_problems))
        session.commit()
        raise PublishBlockedError(" / ".join(file_problems))
    quota.ensure_available(session, quota.estimate_project_units(project), project.channel_id)
    if pub.get("require_channel_identity_check", True):
        expected = project.channel.youtube_channel_id
        if not expected:
            raise PublishBlockedError("channels.yaml に youtube_channel_id を設定してください")
        actual = client.my_channel().get("id")
        quota.charge(session, "channels.list", project.channel_id, project.id)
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
                project_id=project.id,
                language=lang,
                kind=kind,
                file_sha256=out.sha256,
                channel_id=project.channel_id,
            )
            record.privacy_status = privacy
            record.publish_at = publish_at
            record.title = title[:300]
            record.status = "uploading"
            record.error = None
            session.add(record)
            session.flush()
            session.commit()  # keep the record even if the process dies mid-upload

            def _save_session(url: str, rec: Upload = record) -> None:
                rec.session_url = url
                session.commit()

            def _progress(n: int, rec: Upload = record) -> None:
                rec.bytes_sent = n
                session.commit()

            try:
                if not record.session_url:
                    quota.charge(session, "videos.insert", project.channel_id, project.id)
                video_id = client.upload_video(
                    Path(out.path),
                    resource,
                    session_url=record.session_url,
                    on_session=_save_session,
                    on_progress=_progress,
                )
                record.youtube_video_id = video_id
                record.session_url = None
                record.status = "scheduled" if publish_at else "uploaded"
                if kind == "long" and thumb:
                    quota.charge(session, "thumbnails.set", project.channel_id, project.id)
                    client.set_thumbnail(video_id, Path(thumb.path))
                if kind == "long" and subs:
                    quota.charge(session, "captions.insert", project.channel_id, project.id)
                    client.upload_caption(
                        video_id, Path(subs.path), lang, "日本語" if lang == "ja" else "English"
                    )
            except Exception as exc:
                # session_url is kept: the next attempt resumes from the confirmed byte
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


def scheduled_uploads(session: Session) -> list[Upload]:
    return list(
        session.execute(
            select(Upload).where(Upload.status == "scheduled").order_by(Upload.publish_at)
        )
        .scalars()
        .all()
    )


def cancel_scheduled(session: Session, upload: Upload, actor: str, client: Any = None) -> Upload:
    """Cancel a scheduled publish ON YOUTUBE (the video stays private). A local emergency
    stop alone does NOT cancel schedules that YouTube already holds."""
    if upload.status != "scheduled" or not upload.youtube_video_id:
        raise PublishBlockedError("公開予約中の動画ではありません")
    if client is None:
        from app.providers.youtube import YouTubeClient

        client = YouTubeClient(get_settings(), channel_id=upload.channel_id)
    quota.ensure_available(session, quota.unit_cost("videos.list") + quota.unit_cost("videos.update"),
                           upload.channel_id)  # fmt: skip
    quota.charge(session, "videos.list", upload.channel_id, upload.project_id)
    quota.charge(session, "videos.update", upload.channel_id, upload.project_id)
    client.cancel_schedule(upload.youtube_video_id)
    upload.status = "schedule_cancelled"
    upload.publish_at = None
    upload.privacy_status = "private"
    project = session.get(Project, upload.project_id)
    if project is not None and project.status == ProjectStatus.SCHEDULED:
        remaining = [
            u
            for u in scheduled_uploads(session)
            if u.project_id == project.id and u.id != upload.id
        ]
        if not remaining:
            project.status = ProjectStatus.PUBLISHED
            project.scheduled_publish_at = None
    session.add(AuditLog(actor=actor, action="cancel_schedule", target=f"upload:{upload.id}",
                         detail={"video_id": upload.youtube_video_id}))  # fmt: skip
    return upload


def next_publish_slot(channel: Any, now: datetime | None = None) -> datetime | None:
    """Next per-channel publish time from channels.yaml (publish_times / publish_weekdays,
    Asia/Tokyo). Returned as an aware datetime; the operator still confirms it."""
    cfg = (channel.config or {}) if channel is not None else {}
    times = list(cfg.get("publish_times") or [])
    if not times:
        return None
    days = set(cfg.get("publish_weekdays") or range(7))
    tz = ZoneInfo(get_settings().timezone)
    now = now.astimezone(tz) if now else datetime.now(tz)
    from datetime import timedelta

    for add in range(0, 15):
        day = (now + timedelta(days=add)).date()
        if day.weekday() not in days:
            continue
        for t in sorted(times):
            hh, mm = (int(x) for x in str(t).split(":"))
            cand = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            if cand > now + timedelta(hours=1):
                return cand
    return None
