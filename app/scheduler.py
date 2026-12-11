"""Periodic tasks (enqueue only; the worker does the work).

* daily topic discovery for each enabled channel, while the monthly project
  cap and the backlog allow it
* daily analytics fetch
* reminders for projects awaiting approval
* cleanup of temporary files and old logs

Run as a loop (``python -m app.scheduler``) or from cron (``--once``).
"""

from __future__ import annotations

import argparse
import logging
import shutil
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.config import get_settings
from app.database import session_scope
from app.models import Channel, Project, ProjectStatus, SystemSetting, Topic
from app.services import job_manager, runtime_flags
from app.services.bootstrap import configure_logging, sync_channels
from app.services.notification import notify
from app.services.pipeline import projects_this_month

log = logging.getLogger("scheduler")

TASKS = {
    "discover": timedelta(hours=24),
    "analytics": timedelta(hours=24),
    "approval_reminder": timedelta(hours=24),
    "cleanup": timedelta(hours=24),
}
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


def due(session, task: str, now: datetime) -> bool:  # type: ignore[no-untyped-def]
    last = _last_run(session, task)
    return last is None or now - last >= TASKS[task]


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


RUNNERS = {
    "discover": task_discover,
    "analytics": task_analytics,
    "approval_reminder": task_approval_reminder,
    "cleanup": task_cleanup,
}


def tick(now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(ZoneInfo(get_settings().timezone))
    results: dict[str, int] = {}
    with session_scope() as session:
        sync_channels(session)
        if runtime_flags.emergency_stop_active(session):
            log.warning("emergency stop active; scheduler idle")
            return results
        for task, runner in RUNNERS.items():
            if due(session, task, now):
                results[task] = runner(session)
                _mark(session, task, now)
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
