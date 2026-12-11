from __future__ import annotations

import hashlib

from datetime import datetime, timedelta

import pytest

from app.database import session_scope
from app.models import Channel, OutputFile, Project, ProjectStatus, Upload
from app.providers.youtube import YouTubeClient
from app.services import runtime_flags
from app.services.publisher import (
    PublishBlockedError,
    approval_blockers,
    approve,
    build_description,
    upload_project,
)
from tests.conftest import make_project


class FakeYouTube:
    build_video_resource = staticmethod(YouTubeClient.build_video_resource)

    def __init__(self, channel_id="UCxxxxxxxxxxxxxxxxxxxxxx"):
        self.channel_id = channel_id
        self.uploaded = []
        self.thumbs = []
        self.captions = []

    def my_channel(self):
        return {"id": self.channel_id}

    def upload_video(self, path, resource, **kwargs):
        self.uploaded.append((path, resource))
        return f"vid{len(self.uploaded)}"

    def set_thumbnail(self, video_id, path):
        self.thumbs.append(video_id)

    def upload_caption(self, video_id, path, lang, name):
        self.captions.append((video_id, lang))


def _ready_project(s, tmp_path, *, mock=False):
    ch = s.get(Channel, "archaeology")
    ch.youtube_channel_id = "UCxxxxxxxxxxxxxxxxxxxxxx"
    p = make_project(s, mock=mock)
    p.status = ProjectStatus.AWAITING_APPROVAL
    p.quality_report = {"passed": True, "checks": []}
    p.video_metadata = {
        "ja": {"title": "タイトル", "description": "説明", "tags": ["a"]},
        "en": {"title": "Title", "description": "Desc", "tags": ["a"]},
    }
    for lang in ("ja", "en"):
        for kind, ext in (("video", "mp4"), ("thumbnail", "png"), ("subtitle", "srt")):
            f = tmp_path / f"{p.id}-{lang}.{ext}"
            f.write_bytes(f"{lang}{kind}".encode())
            s.add(
                OutputFile(
                    project_id=p.id,
                    kind=kind,
                    language=lang,
                    path=str(f),
                    sha256=hashlib.sha256(f.read_bytes()).hexdigest(),
                )
            )
    s.flush()
    return p


def test_mock_project_cannot_be_approved(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path, mock=True)
        assert any("Mock" in b for b in approval_blockers(p))
        with pytest.raises(PublishBlockedError):
            approve(s, p, "admin")


def test_quality_failure_blocks_approval(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        p.quality_report = {"passed": False, "checks": []}
        with pytest.raises(PublishBlockedError, match="品質"):
            approve(s, p, "admin")


def test_publish_at_must_be_future(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        with pytest.raises(PublishBlockedError, match="未来"):
            approve(s, p, "admin", publish_at=datetime.now() - timedelta(days=1))


def test_approve_and_upload_scheduled_private_once(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "admin", "ok", publish_at=datetime.now() + timedelta(days=2))
        pid = p.id
    client = FakeYouTube()
    with session_scope() as s:
        uploads = upload_project(s, s.get(Project, pid), client)
        assert len(uploads) == 2
        assert s.get(Project, pid).status == ProjectStatus.SCHEDULED
    resource = client.uploaded[0][1]
    assert resource["status"]["privacyStatus"] == "private"
    assert resource["status"]["publishAt"].endswith("Z")
    assert len(client.thumbs) == 2 and len(client.captions) == 2
    # second attempt must not upload the same files again
    with session_scope() as s:
        p = s.get(Project, pid)
        p.status = ProjectStatus.APPROVED
        upload_project(s, p, client)
        assert s.query(Upload).count() == 2
    assert len(client.uploaded) == 2


def test_channel_identity_mismatch_blocks_upload(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "admin")
        with pytest.raises(PublishBlockedError, match="一致しません"):
            upload_project(s, p, FakeYouTube("UCyyyyyyyyyyyyyyyyyyyyyy"))


def test_emergency_stop_and_locked_channel_block_upload(tmp_path):
    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        approve(s, p, "admin")
        runtime_flags.set_flag(s, runtime_flags.EMERGENCY_STOP, True, "t")
        with pytest.raises(PublishBlockedError, match="緊急停止"):
            upload_project(s, p, FakeYouTube())
    with session_scope() as s:
        ch = s.get(Channel, "historical_mystery")
        assert ch.publishing_allowed is False
        p = make_project(s, channel="historical_mystery", title="Mystery")
        p.status = ProjectStatus.AWAITING_APPROVAL
        p.quality_report = {"passed": True}
        assert any("公開機能" in b for b in approval_blockers(p))


def test_publish_at_requires_private():
    with pytest.raises(ValueError):
        YouTubeClient.build_video_resource(
            title="t",
            description="d",
            tags=[],
            category_id="27",
            language="ja",
            privacy_status="public",
            publish_at=datetime(2030, 1, 1),
            contains_synthetic_media=False,
        )


def test_description_contains_sources(tmp_path):
    from app.models import Source

    with session_scope() as s:
        p = _ready_project(s, tmp_path)
        s.add(
            Source(
                project_id=p.id,
                source_key="S1",
                title="LiDAR paper",
                publisher="J. Arch. Sci.",
                published="2023",
                url="https://doi.org/10.1/x",
                content_hash="h",
            )
        )
        s.flush()
        s.refresh(p)
        desc = build_description(s, p, "ja")
        assert "出典" in desc and "LiDAR paper" in desc and "https://doi.org/10.1/x" in desc
