"""Periodic tasks (enqueue only; the worker does the work).

Asia/Tokyo time-of-day schedule (see SCHEDULE): cleanup 03:00, backup 03:30,
topic discovery 06:00, scoring 07:00, selection Mon/Wed/Fri 08:00 (creates a
project only when automatic production is enabled; off initially), analytics
09:00, approval reminder 12:00, posting catch-up 18:00 (private uploads of
human-approved projects only), weekly rule-based ops review Sunday 10:00.
Production and QA follow selection automatically through the job chain.
A DB lock prevents two scheduler processes from running the same slot.

Run as a loop (``python -m app.scheduler``) or from cron (``--once``).
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import socket
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.config import get_settings
from app.database import immediate_session, session_scope
from app.models import Channel, Project, ProjectStatus, SystemSetting, Topic
from app.services import job_manager, runtime_flags
from app.services.bootstrap import configure_logging, sync_channels
from app.services.budget_manager import BudgetService
from app.services.notification import notify
from app.services.pipeline import create_project, projects_this_month
from app.services.publisher import upload_blockers
from app.services.topic_scoring import score_topic

log = logging.getLogger("scheduler")

# Asia/Tokyo schedule: task -> (HH:MM, weekdays or None for every day; 0 = Monday)
SCHEDULE: dict[str, tuple[str, set[int] | None]] = {
    "cleanup": ("03:00", None),
    "backup": ("03:30", None),
    "discover": ("06:00", None),
    "scoring": ("07:00", None),
    "selection": ("08:00", {0, 2, 4}),  # Mon / Wed / Fri
    "analytics": ("09:00", None),
    "approval_reminder": ("12:00", None),
    "posting": ("18:00", None),
    "ops_review": ("10:00", {6}),  # weekly (Sunday), rule-based, no AI
}
LOCK_KEY = "scheduler:lock"
LOCK_TTL = timedelta(minutes=30)
MAX_TOPIC_BACKLOG = 20


def _last_run(session, task: str) -> datetime | None:  # type: ignore[no-untyped-def]
    row = session.get(SystemSetting, f"scheduler:{task}")
    return datetime.fromisoformat(row.value) if row else None


def _mark(session, task: str, now: datetime) -> None:  # type: ignore[no-untyped-def]
    row = session.get(SystemSetting, f"scheduler:{task}")
    if row is None:
        session.add(
            SystemSetting(key=f"scheduler:{task}", value=now.isoformat(), updated_by="scheduler")
        )
    else:
        row.value = now.isoformat()


def slot_for(task: str, now: datetime) -> datetime | None:
    """The most recent scheduled time for ``task`` at or before ``now`` (same day)."""
    at, days = SCHEDULE[task]
    if days is not None and now.weekday() not in days:
        return None
    hh, mm = (int(x) for x in at.split(":"))
    slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return slot if now >= slot else None


def due(session, task: str, now: datetime) -> bool:  # type: ignore[no-untyped-def]
    slot = slot_for(task, now)
    if slot is None:
        return False
    last = _last_run(session, task)
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=now.tzinfo)
    return last is None or last < slot


def acquire_lock(owner: str, now: datetime) -> bool:
    """Cross-process lock (BEGIN IMMEDIATE) so two schedulers never run the same slot."""
    with immediate_session() as session:
        row = session.get(SystemSetting, LOCK_KEY)
        if row is not None:
            holder, _, expires = row.value.partition("|")
            try:
                exp = datetime.fromisoformat(expires)
            except ValueError:
                exp = now - timedelta(seconds=1)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=now.tzinfo)
            if holder != owner and exp > now:
                return False
            row.value = f"{owner}|{(now + LOCK_TTL).isoformat()}"
        else:
            session.add(
                SystemSetting(
                    key=LOCK_KEY, value=f"{owner}|{(now + LOCK_TTL).isoformat()}", updated_by=owner
                )
            )
    return True


def release_lock(owner: str) -> None:
    with immediate_session() as session:
        row = session.get(SystemSetting, LOCK_KEY)
        if row is not None and row.value.startswith(f"{owner}|"):
            session.delete(row)


def task_discover(session) -> int:  # type: ignore[no-untyped-def]
    if projects_this_month(session) >= get_settings().max_monthly_projects:
        return 0
    count = 0
    for ch in session.execute(select(Channel).where(Channel.enabled.is_(True))).scalars():
        backlog = session.execute(
            select(func.count())
            .select_from(Topic)
            .where(Topic.channel_id == ch.id, Topic.status == "new")
        ).scalar_one()
        if backlog < MAX_TOPIC_BACKLOG:
            job_manager.enqueue(session, "discover", channel_id=ch.id, payload={"limit": 5})
            count += 1
    return count


def task_analytics(session) -> int:  # type: ignore[no-untyped-def]
    job_manager.enqueue(session, "analytics", payload={"days": 7})
    return 1


def task_approval_reminder(session) -> int:  # type: ignore[no-untyped-def]
    n = session.execute(
        select(func.count())
        .select_from(Project)
        .where(Project.status == ProjectStatus.AWAITING_APPROVAL)
    ).scalar_one()
    if n:
        notify(
            session, f"承認待ちの企画が{n}件あります", "管理画面の「承認」から確認してください。"
        )
    return int(n)


def task_cleanup(session) -> int:  # type: ignore[no-untyped-def]
    s = get_settings()
    retention = s.section("retention")
    tmp_days = int(retention.get("temporary_files_days", 7))
    log_days = int(retention.get("log_files_days", 90))
    cutoff = time.time() - tmp_days * 86400
    removed = 0
    projects_dir = s.data_dir / "projects"
    for clips in projects_dir.glob("*/render/*/clips"):
        if clips.stat().st_mtime < cutoff:
            shutil.rmtree(clips, ignore_errors=True)
            removed += 1
    for logf in (s.data_dir / "logs").glob("*.log.*"):
        if logf.stat().st_mtime < time.time() - log_days * 86400:
            logf.unlink(missing_ok=True)
            removed += 1
    return removed


def task_scoring(session) -> int:  # type: ignore[no-untyped-def]
    """Re-score open topics with the free rule-based scorer (no AI)."""
    n = 0
    for t in session.execute(select(Topic).where(Topic.status == "new")).scalars():
        result = score_topic(t.title, t.summary, similarity_to_existing=t.similarity)
        if t.score_breakdown.get("method", "rules") == "rules":
            t.score_total = result["total"]
            t.score_breakdown = result["breakdown"] | {"method": "rules"}
            n += 1
    return n


def task_selection(session) -> int:  # type: ignore[no-untyped-def]
    """Mon/Wed/Fri. Creates a project automatically ONLY when automatic production is
    enabled (FULL_AUTO mode + dashboard switch). Otherwise it just notifies the operator."""
    best = (
        session.execute(
            select(Topic)
            .join(Channel, Channel.id == Topic.channel_id)
            .where(
                Topic.status == "new", Topic.duplicate_of_id.is_(None), Channel.enabled.is_(True)
            )
            .order_by(Topic.score_total.desc())
        )
        .scalars()
        .first()
    )
    if best is None:
        return 0
    if not runtime_flags.auto_production_enabled(session):
        notify(session, "企画候補の選定日です", f"最有力候補: {best.title}（{best.score_total}点）")
        return 0
    if projects_this_month(session) >= get_settings().max_monthly_projects:
        return 0
    create_project(session, best)
    return 1


def task_posting(session) -> int:  # type: ignore[no-untyped-def]
    """Catch-up: approved projects whose upload job is missing (e.g. after an emergency
    stop). Uploads are private (+ publishAt chosen at approval); never public directly."""
    n = 0
    for p in session.execute(
        select(Project).where(Project.status == ProjectStatus.APPROVED)
    ).scalars():
        if not upload_blockers(session, p):
            job_manager.enqueue(session, "upload", project_id=p.id, max_attempts=1)
            n += 1
    return n


def task_backup(session) -> int:  # type: ignore[no-untyped-def]
    from scripts.backup import backup

    session.commit()
    backup()
    return 1


def task_ops_review(session) -> int:  # type: ignore[no-untyped-def]
    """Weekly rule-based operations summary (no AI call)."""
    summary = BudgetService().summary(session)
    counts = dict(
        session.execute(select(Project.status, func.count()).group_by(Project.status)).all()
    )
    notify(
        session,
        "週次運用レポート",
        f"今月の支出 {summary.get('monthly_spent')}円 / 承認待ち "
        f"{counts.get(ProjectStatus.AWAITING_APPROVAL, 0)}件 / 保留 "
        f"{counts.get(ProjectStatus.ON_HOLD, 0)}件 / 入力待ち "
        f"{counts.get(ProjectStatus.AWAITING_INPUT, 0)}件",
    )
    return 1


RUNNERS = {
    "cleanup": task_cleanup,
    "backup": task_backup,
    "discover": task_discover,
    "scoring": task_scoring,
    "selection": task_selection,
    "analytics": task_analytics,
    "approval_reminder": task_approval_reminder,
    "posting": task_posting,
    "ops_review": task_ops_review,
}


def tick(now: datetime | None = None, owner: str | None = None) -> dict[str, int]:
    tz = ZoneInfo(get_settings().timezone)
    now = (now or datetime.now(tz)).astimezone(tz)
    owner = owner or f"{socket.gethostname()}:{os.getpid()}"
    results: dict[str, int] = {}
    if not acquire_lock(owner, now):
        log.info("another scheduler holds the lock; skipping")
        return results
    try:
        with session_scope() as session:
            sync_channels(session)
            if runtime_flags.emergency_stop_active(session):
                log.warning("emergency stop active; scheduler idle")
                return results
            for task, runner in RUNNERS.items():
                if due(session, task, now):
                    # mark first: a crash inside the runner must not make it run twice
                    _mark(session, task, now)
                    session.commit()
                    try:
                        results[task] = runner(session)
                        session.commit()
                    except Exception:  # noqa: BLE001 - one task must not stop the others
                        log.exception("scheduler task %s failed", task)
                        session.rollback()
                        results[task] = -1
    finally:
        release_lock(owner)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI MEDIA STUDIO scheduler")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=600)
    args = parser.parse_args(argv)
    configure_logging()
    if args.once:
        log.info("tick: %s", tick())
        return 0
    while True:
        log.info("tick: %s", tick())
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
