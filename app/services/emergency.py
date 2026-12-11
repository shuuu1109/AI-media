"""Emergency stop.

Activating it (dashboard or CLI) immediately:
* blocks new jobs (workers claim nothing), paid API calls (budget service refuses),
  automatic uploads/publishing and the scheduler;
* sends a stop request to running jobs (renders stop between clips);
* records the reason and the operator in the audit log.

It does NOT undo charges already made by external APIs, and it does NOT cancel
publish schedules that YouTube already holds: those have to be cancelled per
video (``publisher.cancel_scheduled``), which the emergency page lists.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditLog
from app.services import job_manager, runtime_flags
from app.services.notification import notify
from app.services.publisher import scheduled_uploads


def activate(session: Session, actor: str, reason: str) -> dict[str, Any]:
    reason = reason.strip()[:1000] or "理由未記入"
    runtime_flags.set_flag(session, runtime_flags.EMERGENCY_STOP, True, actor)
    runtime_flags.set_text(session, runtime_flags.EMERGENCY_REASON, reason, actor)
    jobs = job_manager.request_stop_all(session)
    scheduled = scheduled_uploads(session)
    detail = {"reason": reason, **jobs, "youtube_scheduled": len(scheduled)}
    session.add(AuditLog(actor=actor, action="emergency_stop_on", target="system", detail=detail))
    notify(
        session,
        "緊急停止が有効になりました",
        f"理由: {reason} / 操作者: {actor} / 実行中ジョブへ停止要求 {jobs['stop_requested_running']}件"
        f" / YouTube側の公開予約 {len(scheduled)}件は別途取り消しが必要です",
        level="warning",
    )
    return detail


def deactivate(session: Session, actor: str, note: str = "") -> None:
    runtime_flags.set_flag(session, runtime_flags.EMERGENCY_STOP, False, actor)
    session.add(
        AuditLog(actor=actor, action="emergency_stop_off", target="system", detail={"note": note})
    )
    notify(session, "緊急停止を解除しました", f"操作者: {actor}")
