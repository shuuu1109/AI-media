"""Operations: emergency stop, YouTube schedule cancel / resume / quota, approval
integrity, scheduler double-run prevention, backup/restore, worker crash recovery."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from app.database import session_scope
from app.models import (
    Approval,
    AuditLog,
    Channel,
    Job,
    JobStatus,
    Project,
    ProjectStatus,
    SystemSetting,
    Upload,
)
from app.providers.youtube import TokenStore, YouTubeClient
from app.services import emergency, job_manager, runtime_flags, youtube_quota
from app.services.publisher import (
    PublishBlockedError,
    approve,
    cancel_scheduled,
    next_publish_slot,
    scheduled_uploads,
    upload_project,
)
from tests.conftest import make_project
from tests.test_publishing import FakeYouTube, _ready_project


class FakeScheduleClient:
    def __init__(self):
        self.cancelled = []

    def cancel_schedule(self, video_id):
        self.cancelled.append(video_id)
        return {"id": video_id}


def _scheduled(s, tmp_path):
    p = _ready_project(s, tmp_path)
    approve(s, p, "op", publish_at=datetime.now(ZoneInfo("Asia/Tokyo")) + timedelta(days=2))
    upload_project(s, p, FakeYouTube())
    return p


# --- emergency stop ---------------------------------------------------------


def test_emergency_stop_records_reason_and_stops_running_jobs(tmp_path):
    with session_scope() as s:
        p = _scheduled(s, tmp_path)
        running = job_manager.enqueue(s, "render", project_id=p.id)
        queued = job_manager.enqueue(s, "research", project_id=make_project(s).id)
        running.status = JobStatus.RUNNING
        s.flush()
        rid, qid = running.id, queued.id
        detail = emergency.activate(s, "op", "誤った情報を含む可能性")
        assert detail["stop_requested_running"] == 1 and detail["held_queued"] == 1
        assert detail["youtube_scheduled"] == 2  # ja + en long videos still scheduled on YouTube
    assert job_manager.stop_requested(rid) is True
    assert job_manager.claim_next("w") is None  # no new jobs
    with session_scope() as s:
        assert runtime_flags.emergency_reason(s) == "誤った情報を含む可能性"
        assert s.get(Job, qid).status == JobStatus.QUEUED  # held, not destroyed
        assert s.execute(
            select(AuditLog).where(AuditLog.action == "emergency_stop_on")
        ).scalar_one()
        emergency.deactivate(s, "op")
    with session_scope() as s:
        assert not runtime_flags.emergency_stop_active(s)


def test_schedule_cancel_on_youtube(tmp_path):
    with session_scope() as s:
        _scheduled(s, tmp_path)
        ups = scheduled_uploads(s)
        assert len(ups) == 2
        client = FakeScheduleClient()
        cancel_scheduled(s, ups[0], "op", client=client)
        assert client.cancelled == [ups[0].youtube_video_id]
        assert ups[0].status == "schedule_cancelled" and ups[0].publish_at is None
        with pytest.raises(PublishBlockedError):
            cancel_scheduled(s, ups[0], "op", client=client)  # not scheduled any more
        assert youtube_quota.used_today(s) > 0  # quota was accounted


def test_cancel_schedule_http_keeps_other_status_fields():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"items": [{"status": {
                "privacyStatus": "private", "publishAt": "2030-01-01T00:00:00Z",
                "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True,
                "uploadStatus": "processed"}}]})  # fmt: skip
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=seen["body"])

    client = YouTubeClient(transport=httpx.MockTransport(handler))
    client._headers = lambda: {"authorization": "Bearer x"}  # type: ignore[method-assign]
    client.cancel_schedule("vid1")
    status = seen["body"]["status"]
    assert "publishAt" not in status and status["privacyStatus"] == "private"
    assert status["containsSyntheticMedia"] is True and "uploadStatus" not in status


# --- approval integrity -----------------------------------------------------


def test_file_changed_after_approval_blocks_upload_and_revokes(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "op")
        video = next(o for o in p.outputs if o.kind == "video" and o.language == "ja")
        with open(video.path, "ab") as fh:
            fh.write(b"tampered")
        fake = FakeYouTube()
        with pytest.raises(PublishBlockedError, match="変更"):
            upload_project(s, p, fake)
        assert fake.uploaded == [] and p.status == ProjectStatus.ON_HOLD and p.approved_by is None
        assert s.execute(select(Approval).where(Approval.action == "revoked")).scalars().first()


def test_rerender_after_approval_revokes(tmp_path):
    from app.services.renderer import _record_output

    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "op")
        new = tmp_path / "new-thumb.png"
        new.write_bytes(b"new")
        _record_output(s, p, "thumbnail", "ja", new)
        assert p.status == ProjectStatus.ON_HOLD and p.approved_by is None


def test_mock_project_is_never_uploaded(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path, mock=True)
        p.status = ProjectStatus.APPROVED
        p.approved_by = "op"
        fake = FakeYouTube()
        with pytest.raises(PublishBlockedError, match="Mock"):
            upload_project(s, p, fake)
        assert fake.uploaded == []


def test_channel_tokens_are_separate_and_mismatch_blocks(tmp_path, settings):
    a = TokenStore(settings, "archaeology")
    b = TokenStore(settings, "corporate")
    assert a.path != b.path and a.path.name == "youtube_token_archaeology.enc"
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "op")
        with pytest.raises(PublishBlockedError, match="一致しません"):
            upload_project(s, p, FakeYouTube(channel_id="UCother"))


def test_quota_exhaustion_blocks_upload(tmp_path, settings):
    settings.app_yaml["publishing"]["quota"] = {"daily_limit": 100}
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "op")
        with pytest.raises(youtube_quota.QuotaExceededError):
            upload_project(s, p, FakeYouTube())


def test_per_channel_publish_slot():
    ch = Channel(id="x", name_ja="x", name_en="x", config={"publish_times": ["19:00"],
                                                         "publish_weekdays": [2]})  # fmt: skip
    tz = ZoneInfo("Asia/Tokyo")
    slot = next_publish_slot(ch, datetime(2026, 12, 7, 10, 0, tzinfo=tz))  # Monday
    assert slot == datetime(2026, 12, 9, 19, 0, tzinfo=tz)  # Wednesday 19:00


# --- resumable upload / worker crash ----------------------------------------


def test_resumable_upload_continues_after_crash(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(bytes(range(256)) * 4096)  # 1 MiB
    size = video.stat().st_size
    received = bytearray()
    state = {"fail_after": 1, "puts": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, headers={"location": "https://upload.example/session1"})
        rng = request.headers["content-range"]
        if rng.startswith("bytes */"):
            return httpx.Response(308, headers={"range": f"bytes=0-{len(received) - 1}"})
        state["puts"] += 1
        if state["puts"] > state["fail_after"]:
            raise httpx.ConnectError("network lost", request=request)
        received.extend(request.content)
        if len(received) >= size:
            return httpx.Response(200, json={"id": "vidX"})
        return httpx.Response(308, headers={"range": f"bytes=0-{len(received) - 1}"})

    client = YouTubeClient(transport=httpx.MockTransport(handler))
    client._headers = lambda: {"authorization": "Bearer x"}  # type: ignore[method-assign]
    saved = {}
    with pytest.raises(httpx.ConnectError):
        client.upload_video(video, {}, on_session=lambda u: saved.setdefault("url", u),
                            chunk_size=256 * 1024)  # fmt: skip
    assert saved["url"] == "https://upload.example/session1" and len(received) == 256 * 1024
    state["fail_after"] = 99
    vid = client.upload_video(video, {}, session_url=saved["url"], chunk_size=256 * 1024)
    assert vid == "vidX" and bytes(received) == video.read_bytes()


def test_stale_running_job_is_requeued_after_worker_crash():
    with session_scope() as s:
        job = job_manager.enqueue(s, "render", project_id=make_project(s).id)
        jid = job.id
    claimed = job_manager.claim_next("worker-1")
    assert claimed is not None and claimed.id == jid
    # worker dies; later another worker recovers the job
    assert job_manager.recover_stale(datetime.utcnow() + timedelta(hours=3)) == 1
    again = job_manager.claim_next("worker-2")
    assert again is not None and again.id == jid and again.attempts == 2


def test_failed_upload_keeps_session_for_resume(tmp_path):
    class Flaky(FakeYouTube):
        def upload_video(self, path, resource, **kw):
            kw["on_session"]("https://upload.example/s")
            raise httpx.ConnectError("boom")

    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "op")
        with pytest.raises(httpx.ConnectError):
            upload_project(s, p, Flaky())
        rec = s.execute(select(Upload)).scalars().first()
        assert rec.status == "failed" and rec.session_url == "https://upload.example/s"


# --- scheduler --------------------------------------------------------------


def test_scheduler_runs_each_slot_once_and_respects_lock():
    from app import scheduler

    tz = ZoneInfo("Asia/Tokyo")
    monday_0810 = datetime(2026, 12, 7, 8, 10, tzinfo=tz)
    first = scheduler.tick(monday_0810, owner="a")
    assert {"discover", "scoring", "selection", "backup", "cleanup"} <= set(first)
    assert "analytics" not in first  # 09:00 not reached yet
    assert scheduler.tick(monday_0810 + timedelta(minutes=5), owner="a") == {}
    # another scheduler process holding the lock -> nothing runs
    assert scheduler.acquire_lock("other", monday_0810 + timedelta(hours=2))
    assert scheduler.tick(monday_0810 + timedelta(hours=2), owner="a") == {}
    scheduler.release_lock("other")
    later = scheduler.tick(monday_0810 + timedelta(hours=2), owner="a")
    assert "analytics" in later and "discover" not in later
    tuesday = scheduler.tick(monday_0810 + timedelta(days=1), owner="a")
    assert "selection" not in tuesday  # Mon/Wed/Fri only


def test_selection_does_not_create_projects_unless_auto_production_enabled():
    from app import scheduler
    from app.models import Topic
    from app.services.deduplication import fingerprint

    with session_scope() as s:
        s.add(Topic(channel_id="archaeology", title="Candidate topic", fingerprint=fingerprint("c"),
                    score_total=50))  # fmt: skip
    with session_scope() as s:
        assert scheduler.task_selection(s) == 0
        assert s.execute(select(Project)).scalars().first() is None


# --- backup / restore -------------------------------------------------------


def test_backup_and_restore_roundtrip(settings):
    from scripts.backup import backup
    from scripts.restore import restore

    with session_scope() as s:
        s.add(SystemSetting(key="marker", value="before"))
    (settings.path("secrets") / "youtube_token_archaeology.enc").write_bytes(b"encrypted")
    archive = backup()
    with session_scope() as s:
        s.get(SystemSetting, "marker").value = "after"
    (settings.path("secrets") / "youtube_token_archaeology.enc").unlink()
    from app import database

    database.get_engine().dispose()
    target = restore(archive)
    assert target.with_suffix(".before-restore").exists()
    with session_scope() as s:
        assert s.get(SystemSetting, "marker").value == "before"
    assert (settings.path("secrets") / "youtube_token_archaeology.enc").read_bytes() == b"encrypted"


def test_restore_rejects_unsafe_archive(tmp_path):
    import io
    import tarfile

    from scripts.restore import restore

    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(bad, "w:gz") as tar:
        info = tarfile.TarInfo("../evil.txt")
        data = b"x"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(SystemExit, match="unsafe"):
        restore(bad)
