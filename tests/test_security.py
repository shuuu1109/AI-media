from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.security import LoginThrottle, hash_password, verify_password
from tests.conftest import TEST_PASSWORD


@pytest.fixture
def client():
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def login(client) -> str:
    r = client.post(
        "/login", data={"username": "admin", "password": TEST_PASSWORD}, follow_redirects=False
    )
    assert r.status_code == 303
    page = client.get("/settings").text
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def test_password_hashing():
    h = hash_password("a-long-password")
    assert h.startswith("scrypt$") and verify_password("a-long-password", h)
    assert not verify_password("wrong-password", h)
    assert not verify_password("x", "garbage")
    with pytest.raises(ValueError):
        hash_password("short")


def test_unauthenticated_requests_are_rejected(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/api/status").status_code == 401
    assert client.get("/healthz").json()["status"] == "ok"


def test_wrong_password_and_throttle(client):
    r = client.post("/login", data={"username": "admin", "password": "nope"})
    assert r.status_code == 401
    t = LoginThrottle(max_failures=2, window_seconds=60)
    t.failure("ip")
    assert not t.blocked("ip")
    t.failure("ip")
    assert t.blocked("ip")


def test_login_pages_and_security_headers(client):
    login(client)
    for path in [
        "/",
        "/channels",
        "/topics",
        "/projects",
        "/jobs",
        "/budget",
        "/approvals",
        "/publishing",
        "/analytics",
        "/settings",
    ]:
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in r.headers["content-security-policy"]
    status = client.get("/api/status").json()
    assert status["flags"]["mock_mode"] is True


def test_csrf_required_for_state_changes(client):
    token = login(client)
    r = client.post("/settings/flags", data={"flag": "emergency_stop", "value": "on"})
    assert r.status_code == 403
    r = client.post(
        "/settings/flags", data={"flag": "emergency_stop", "value": "on", "csrf_token": "wrong"}
    )
    assert r.status_code == 403
    r = client.post(
        "/settings/flags",
        data={"flag": "emergency_stop", "value": "on", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert client.get("/api/status").json()["flags"]["emergency_stop"] is True


def test_dashboard_cannot_enable_paid_api_when_env_disables_it(client):
    token = login(client)
    r = client.post(
        "/settings/flags",
        data={"flag": "paid_api_enabled", "value": "on", "csrf_token": token},
        follow_redirects=False,
    )
    assert "err=" in r.headers["location"]
    r = client.post(
        "/settings/flags",
        data={"flag": "auto_publish_enabled", "value": "on", "csrf_token": token},
        follow_redirects=False,
    )
    assert "err=" in r.headers["location"]


def test_tampered_session_cookie_rejected(client):
    login(client)
    client.cookies.set("ams_session", "tampered.value.sig")
    assert client.get("/api/status").status_code == 401


def test_file_download_rejects_paths_outside_project_dir(client, tmp_path):
    from app.database import session_scope
    from app.models import OutputFile
    from tests.conftest import make_project

    login(client)
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    with session_scope() as s:
        p = make_project(s)
        out = OutputFile(
            project_id=p.id, kind="video", language="ja", path=str(secret), sha256="0" * 64
        )
        s.add(out)
        s.flush()
        pid, oid = p.id, out.id
    assert client.get(f"/projects/{pid}/files/{oid}").status_code == 404
