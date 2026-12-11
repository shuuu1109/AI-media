from __future__ import annotations

from datetime import timedelta

from app.database import session_scope
from app.models import Job, JobStatus, utcnow
from app.services import job_manager, runtime_flags


def _enqueue(job_type, **kw):
    with session_scope() as s:
        return job_manager.enqueue(s, job_type, **kw).id


def test_enqueue_dedupes_active_jobs():
    a = _enqueue("research", project_id=None, channel_id="archaeology")
    b = _enqueue("research", project_id=None, channel_id="archaeology")
    assert a == b
    c = _enqueue("competitor", channel_id="archaeology", dedupe=False)
    d = _enqueue("competitor", channel_id="archaeology", dedupe=False)
    assert c != d


def test_claim_respects_priority_and_render_concurrency():
    low = _enqueue("render", channel_id="a", priority=200)
    high = _enqueue("render", channel_id="b", priority=10)
    other = _enqueue("analytics")
    first = job_manager.claim_next("w1")
    assert first.id == high
    second = job_manager.claim_next("w2")  # render group is full (limit 1)
    assert second.id == other
    assert job_manager.claim_next("w3") is None
    job_manager.complete(first.id, {"ok": True})
    assert job_manager.claim_next("w3").id == low


def test_emergency_stop_blocks_claims():
    _enqueue("analytics")
    with session_scope() as s:
        runtime_flags.set_flag(s, runtime_flags.EMERGENCY_STOP, True, "t")
    assert job_manager.claim_next("w") is None
    with session_scope() as s:
        runtime_flags.set_flag(s, runtime_flags.EMERGENCY_STOP, False, "t")
    assert job_manager.claim_next("w") is not None


def test_fail_retry_then_final_failure_and_blocked():
    jid = _enqueue("analytics", max_attempts=2)
    job = job_manager.claim_next("w")
    updated = job_manager.fail(job.id, "boom", retryable=True)
    assert updated.status == JobStatus.QUEUED and updated.run_after > utcnow()
    with session_scope() as s:
        s.get(Job, jid).run_after = utcnow() - timedelta(seconds=1)
    job = job_manager.claim_next("w")
    assert job.attempts == 2
    assert job_manager.fail(job.id, "boom", retryable=True).status == JobStatus.FAILED
    jid2 = _enqueue("discover", channel_id="x")
    job2 = job_manager.claim_next("w")
    assert job2.id == jid2
    assert (
        job_manager.fail(job2.id, "budget", retryable=False, blocked=True).status
        == JobStatus.BLOCKED
    )
    with session_scope() as s:
        assert job_manager.retry(s, jid2)
        assert s.get(Job, jid2).status == JobStatus.QUEUED


def test_recover_stale_jobs():
    jid = _enqueue("analytics", max_attempts=3)
    job_manager.claim_next("dead-worker")
    assert job_manager.recover_stale(utcnow() + timedelta(hours=4)) == 1
    with session_scope() as s:
        assert s.get(Job, jid).status == JobStatus.QUEUED


def test_cancel():
    jid = _enqueue("analytics")
    with session_scope() as s:
        assert job_manager.cancel(s, jid)
        assert not job_manager.cancel(s, jid)
