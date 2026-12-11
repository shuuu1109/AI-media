"""Persistent job queue on SQLite (no Redis/Celery needed).

Jobs are claimed with BEGIN IMMEDIATE so several worker processes can run
safely. Concurrency per job group is limited (render: 1, research: 2 by
default). Emergency stop prevents any new job from being claimed.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import immediate_session, session_scope
from app.models import Job, JobStatus, utcnow
from app.services import runtime_flags

RENDER_GROUP = {"narrate", "render", "shorts"}
RESEARCH_GROUP = {"research", "discover", "competitor"}
STALE_AFTER = timedelta(hours=3)


def group_of(job_type: str) -> str:
    if job_type in RENDER_GROUP:
        return "render"
    if job_type in RESEARCH_GROUP:
        return "research"
    return "default"


def group_limit(group: str) -> int:
    op = get_settings().section("operation")
    if group == "render":
        return int(op.get("max_concurrent_render_jobs", 1))
    if group == "research":
        return int(op.get("max_concurrent_research_jobs", 2))
    return 4


def enqueue(
    session: Session,
    job_type: str,
    *,
    project_id: int | None = None,
    channel_id: str | None = None,
    payload: dict[str, Any] | None = None,
    priority: int = 100,
    run_after: datetime | None = None,
    max_attempts: int | None = None,
    dedupe: bool = True,
) -> Job:
    existing = (
        None
        if not dedupe
        else session.execute(
            select(Job).where(
                Job.job_type == job_type,
                Job.project_id == project_id
                if project_id is not None
                else Job.project_id.is_(None),
                Job.channel_id == channel_id
                if channel_id is not None
                else Job.channel_id.is_(None),
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return existing
    retry = get_settings().budgets_yaml.get("retry", {}) or {}
    job = Job(
        job_type=job_type,
        project_id=project_id,
        channel_id=channel_id,
        payload=payload or {},
        priority=priority,
        run_after=run_after or utcnow(),
        max_attempts=max_attempts or int(retry.get("max_attempts", 2)),
    )
    session.add(job)
    session.flush()
    return job


def claim_next(worker_id: str, job_types: set[str] | None = None) -> Job | None:
    with immediate_session() as session:
        if runtime_flags.emergency_stop_active(session):
            return None
        running = dict(
            session.execute(
                select(Job.job_type, func.count())
                .where(Job.status == JobStatus.RUNNING)
                .group_by(Job.job_type)
            ).all()
        )
        running_by_group: dict[str, int] = {}
        for jt, n in running.items():
            running_by_group[group_of(jt)] = running_by_group.get(group_of(jt), 0) + n
        candidates = (
            session.execute(
                select(Job)
                .where(Job.status == JobStatus.QUEUED, Job.run_after <= utcnow())
                .order_by(Job.priority, Job.id)
                .limit(50)
            )
            .scalars()
            .all()
        )
        for job in candidates:
            if job_types and job.job_type not in job_types:
                continue
            group = group_of(job.job_type)
            if running_by_group.get(group, 0) >= group_limit(group):
                continue
            job.status = JobStatus.RUNNING
            job.locked_by = worker_id
            job.started_at = utcnow()
            job.attempts += 1
            session.flush()
            session.expunge(job)
            return job
    return None


def complete(job_id: int, result: dict[str, Any] | None = None) -> None:
    with immediate_session() as session:
        job = session.get(Job, job_id)
        if job is None:
            return
        job.status = JobStatus.SUCCEEDED
        job.result = result or {}
        job.error = None
        job.finished_at = utcnow()


def fail(job_id: int, error: str, *, retryable: bool, blocked: bool = False) -> Job | None:
    with immediate_session() as session:
        job = session.get(Job, job_id)
        if job is None:
            return None
        job.error = error[:4000]
        job.finished_at = utcnow()
        if blocked:
            job.status = JobStatus.BLOCKED
        elif retryable and job.attempts < job.max_attempts:
            job.status = JobStatus.QUEUED
            job.locked_by = None
            job.run_after = utcnow() + timedelta(minutes=2 * job.attempts)
        else:
            job.status = JobStatus.FAILED
        session.flush()
        session.expunge(job)
        return job


def cancel(session: Session, job_id: int) -> bool:
    """Queued/blocked/failed jobs are cancelled at once. A running job gets a stop
    request that the worker honours at its next checkpoint (e.g. between clips)."""
    job = session.get(Job, job_id)
    if job is None:
        return False
    if job.status == JobStatus.RUNNING:
        job.payload = {**(job.payload or {}), "stop_requested": True}
        return True
    if job.status not in {JobStatus.QUEUED, JobStatus.BLOCKED, JobStatus.FAILED}:
        return False
    job.status = JobStatus.CANCELLED
    job.finished_at = utcnow()
    return True


def stop_requested(job_id: int) -> bool:
    with session_scope() as session:
        if runtime_flags.emergency_stop_active(session):
            return True
        job = session.get(Job, job_id)
        return job is None or bool((job.payload or {}).get("stop_requested"))


def request_stop_all(session: Session) -> dict[str, int]:
    """Emergency stop: running jobs get a stop request; queued jobs are kept but no worker
    claims anything while the stop is active (they resume after the stop is lifted)."""
    queued = running = 0
    for job in session.execute(
        select(Job).where(Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]))
    ).scalars():
        if job.status == JobStatus.QUEUED:
            queued += 1
        else:
            job.payload = {**(job.payload or {}), "stop_requested": True}
            running += 1
    return {"held_queued": queued, "stop_requested_running": running}


def mark_cancelled(job_id: int, reason: str) -> None:
    with immediate_session() as session:
        job = session.get(Job, job_id)
        if job is None:
            return
        job.status = JobStatus.CANCELLED
        job.error = reason[:4000]
        job.finished_at = utcnow()


def retry(session: Session, job_id: int) -> bool:
    job = session.get(Job, job_id)
    if job is None or job.status not in {JobStatus.FAILED, JobStatus.BLOCKED, JobStatus.CANCELLED}:
        return False
    job.status = JobStatus.QUEUED
    job.attempts = 0
    job.error = None
    job.locked_by = None
    job.run_after = utcnow()
    return True


def recover_stale(now: datetime | None = None) -> int:
    """Running jobs whose worker died are re-queued (or failed if out of attempts)."""
    cutoff = (now or utcnow()) - STALE_AFTER
    with immediate_session() as session:
        stale = (
            session.execute(
                select(Job).where(Job.status == JobStatus.RUNNING, Job.started_at < cutoff)
            )
            .scalars()
            .all()
        )
        for job in stale:
            job.status = JobStatus.QUEUED if job.attempts < job.max_attempts else JobStatus.FAILED
            job.error = "worker lost (stale lock)"
            job.locked_by = None
        return len(stale)


def counts(session: Session) -> dict[str, int]:
    rows = session.execute(select(Job.status, func.count()).group_by(Job.status)).all()
    return {status: int(n) for status, n in rows}
