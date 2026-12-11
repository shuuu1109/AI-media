"""New admin screens render and their forms enforce CSRF + validation."""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.database import session_scope
from tests.conftest import make_project
from tests.test_security import login


@pytest.fixture
def client():
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def test_new_pages_render(client):
    login(client)
    with session_scope() as s:
        pid = make_project(s).id
    for url in ("/mode", "/voices", "/usage", "/emergency", "/assets",
                f"/assets?project_id={pid}", f"/projects/{pid}/prompts", f"/projects/{pid}"):  # fmt: skip
        r = client.get(url)
        assert r.status_code == 200, url
    assert "FREE_ASSISTED" in client.get("/mode").text
    assert "コピー" in client.get(f"/projects/{pid}/prompts").text


def test_import_and_upload_forms(client):
    token = login(client)
    with session_scope() as s:
        pid = make_project(s).id
    r = client.post(f"/projects/{pid}/import", data={"kind": "script_ja", "fmt": "json",
                    "text": "{broken", "csrf_token": token}, follow_redirects=False)  # fmt: skip
    assert r.status_code == 303 and "err=" in r.headers["location"]
    r = client.post(f"/projects/{pid}/import", data={"kind": "script_ja", "text": "x"},
                    follow_redirects=False)  # fmt: skip
    assert r.status_code == 403  # CSRF
    buf = io.BytesIO()
    Image.new("RGB", (640, 360), (10, 20, 30)).save(buf, format="PNG")
    r = client.post(
        "/assets/upload",
        data={"category": "own_graph", "csrf_token": token},
        files={"file": ("g.png", buf.getvalue(), "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    r = client.post(
        "/assets/upload",
        data={"category": "real_photo", "csrf_token": token},
        files={"file": ("x.png", b"not-an-image", "image/png")},
        follow_redirects=False,
    )
    assert "err=" in r.headers["location"]


def test_mode_and_emergency_forms(client):
    token = login(client)
    r = client.post(
        "/mode", data={"mode": "FULL_AUTO", "csrf_token": token}, follow_redirects=False
    )
    assert "err=" in r.headers["location"]
    r = client.post("/settings/flags", data={"flag": "emergency_stop", "value": "on",
                    "reason": "テスト停止", "csrf_token": token}, follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    page = client.get("/emergency").text
    assert "テスト停止" in page and "取り消されません" in page


def test_approval_prefills_channel_slot_and_oauth_per_channel(client, monkeypatch, tmp_path):
    from tests.test_publishing import _ready_project

    login(client)
    with session_scope() as s:
        _ready_project(s, tmp_path)
    html = client.get("/approvals").text
    # archaeology publishes at 19:00 (channels.yaml) -> prefilled datetime-local value
    assert 'name="publish_at" value="20' in html and 'T19:00"' in html

    from app.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "youtube_client_id", "cid", raising=False)
    monkeypatch.setattr(s, "youtube_redirect_uri", "https://x/cb", raising=False)
    monkeypatch.setattr(s, "youtube_token_encryption_key", "k", raising=False)
    html = client.get("/publishing").text
    assert "/publishing/oauth/start?channel=archaeology" in html
