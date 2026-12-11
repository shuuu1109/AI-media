from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

_BASE = Path(tempfile.mkdtemp(prefix="ams-test-"))
os.environ.update(
    {
        "APP_ENV": "test",
        "APP_SECRET_KEY": "test-secret-key-not-for-production-0123456789",
        "ADMIN_USERNAME": "admin",
        "MOCK_MODE": "true",
        "PAID_API_ENABLED": "false",
        "EMERGENCY_STOP": "false",
        "DATA_DIR": str(_BASE / "data"),
        "DATABASE_URL": f"sqlite:///{_BASE / 'boot.db'}",
        "VIDEO_WIDTH": "320",
        "VIDEO_HEIGHT": "180",
        "VIDEO_FPS": "15",
        "SHORTS_WIDTH": "180",
        "SHORTS_HEIGHT": "320",
        "NOTIFICATION_WEBHOOK_URL": "",
    }
)
from app.security import hash_password  # noqa: E402

TEST_PASSWORD = "correct-horse-battery"
os.environ["ADMIN_PASSWORD_HASH"] = hash_password(TEST_PASSWORD)

from app import config as app_config  # noqa: E402
from app import database  # noqa: E402

FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
requires_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")


@pytest.fixture(autouse=True)
def fresh_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    app_config.reset_settings_cache()
    settings = app_config.get_settings()
    # Short videos so the full pipeline renders quickly in CI.
    settings.app_yaml["video"].update(
        {"min_duration_seconds": 5, "target_duration_seconds": 30, "max_duration_seconds": 600}
    )
    settings.app_yaml["shorts"].update({"min_duration_seconds": 3, "max_duration_seconds": 60})
    database.init_engine(settings.database_url)
    database.create_all()
    from app.database import session_scope
    from app.services.bootstrap import sync_channels

    with session_scope() as session:
        sync_channels(session)
    yield tmp_path
    database.get_engine().dispose()
    app_config.reset_settings_cache()


@pytest.fixture
def settings():
    return app_config.get_settings()


@pytest.fixture
def db():
    session = database.SessionLocal()
    try:
        yield session
        session.commit()
    finally:
        session.close()


def make_project(
    session, *, mock: bool = False, channel: str = "archaeology", title: str | None = None
):
    from app.models import Project, Topic
    from app.services.deduplication import fingerprint

    t = title or "Maya LiDAR causeways"
    topic = Topic(
        channel_id=channel,
        title=t,
        summary="",
        keywords=["Maya"],
        fingerprint=fingerprint(t),
        contains_mock=mock,
    )
    session.add(topic)
    session.flush()
    project = Project(
        channel_id=channel, topic_id=topic.id, title=t, month_key="2026-12", contains_mock=mock
    )
    session.add(project)
    session.flush()
    return project


def set_production_mode(mode: str) -> None:
    from app.database import session_scope
    from app.services import production_mode

    with session_scope() as session:
        production_mode.set_mode(session, mode, "test")
