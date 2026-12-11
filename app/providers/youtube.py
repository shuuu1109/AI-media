"""YouTube Data API v3 client (official API only).

* OAuth tokens are stored encrypted (Fernet) at data/secrets/youtube_token.enc.
* Upload uses the resumable upload protocol.
* Videos are uploaded as ``private``; scheduled publishing uses ``status.publishAt``
  (which YouTube requires to be combined with privacyStatus=private).
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings, get_settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - endpoint, not a secret
API_BASE = "https://www.googleapis.com/youtube/v3"
UPLOAD_BASE = "https://www.googleapis.com/upload/youtube/v3"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


class YouTubeNotConfiguredError(RuntimeError):
    pass


class YouTubeAPIError(RuntimeError):
    pass


class TokenStore:
    """Encrypted OAuth token. One file per channel (``youtube_token_<channel>.enc``); the
    legacy single file ``youtube_token.enc`` is read only as a fallback. Whatever token is
    used, uploads still verify that the authorised channel id matches channels.yaml."""

    def __init__(self, settings: Settings | None = None, channel_id: str | None = None) -> None:
        self.settings = settings or get_settings()
        secrets_dir = self.settings.path("secrets")
        self.legacy_path = secrets_dir / "youtube_token.enc"
        if channel_id:
            safe = re.sub(r"[^A-Za-z0-9_-]", "_", channel_id)[:64]
            self.path = secrets_dir / f"youtube_token_{safe}.enc"
        else:
            self.path = self.legacy_path

    def _fernet(self) -> Fernet:
        key = self.settings.youtube_token_encryption_key
        if not key:
            raise YouTubeNotConfiguredError("YOUTUBE_TOKEN_ENCRYPTION_KEY is not set")
        return Fernet(key.encode())

    def save(self, token: dict[str, Any]) -> None:
        data = self._fernet().encrypt(json.dumps(token).encode("utf-8"))
        self.path.write_bytes(data)
        self.path.chmod(0o600)

    def _readable(self) -> Path | None:
        if self.path.exists():
            return self.path
        return self.legacy_path if self.legacy_path.exists() else None

    def load(self) -> dict[str, Any] | None:
        path = self._readable()
        if path is None:
            return None
        try:
            return json.loads(self._fernet().decrypt(path.read_bytes()))
        except InvalidToken as exc:
            raise YouTubeNotConfiguredError("token file cannot be decrypted") from exc

    def exists(self) -> bool:
        return self._readable() is not None


class YouTubeClient:
    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        token_store: TokenStore | None = None,
        channel_id: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.transport = transport
        self.channel_id = channel_id
        self.tokens = token_store or TokenStore(self.settings, channel_id)

    # ---- OAuth -------------------------------------------------------------
    def configured(self) -> bool:
        s = self.settings
        return bool(
            s.youtube_client_id
            and s.youtube_client_secret
            and s.youtube_token_encryption_key
            and self.tokens.exists()
        )

    def authorization_url(self, state: str) -> str:
        s = self.settings
        if not (s.youtube_client_id and s.youtube_redirect_uri):
            raise YouTubeNotConfiguredError("YOUTUBE_CLIENT_ID / YOUTUBE_REDIRECT_URI missing")
        query = urlencode(
            {
                "client_id": s.youtube_client_id,
                "redirect_uri": s.youtube_redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
            }
        )
        return f"{AUTH_URL}?{query}"

    def _client(self, timeout: float = 60) -> httpx.Client:
        return httpx.Client(timeout=timeout, transport=self.transport)

    def exchange_code(self, code: str) -> dict[str, Any]:
        s = self.settings
        with self._client() as client:
            resp = client.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": s.youtube_client_id,
                    "client_secret": s.youtube_client_secret,
                    "redirect_uri": s.youtube_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        if resp.status_code >= 400:
            raise YouTubeAPIError(f"token exchange failed: HTTP {resp.status_code}")
        token = resp.json()
        token["obtained_at"] = time.time()
        self.tokens.save(token)
        return token

    def access_token(self) -> str:
        token = self.tokens.load()
        if not token:
            raise YouTubeNotConfiguredError("YouTube is not authorized (run authorize_youtube.py)")
        expires = float(token.get("obtained_at", 0)) + float(token.get("expires_in", 0)) - 120
        if time.time() < expires and token.get("access_token"):
            return str(token["access_token"])
        if not token.get("refresh_token"):
            raise YouTubeNotConfiguredError("refresh token missing; re-authorize")
        s = self.settings
        with self._client() as client:
            resp = client.post(
                TOKEN_URL,
                data={
                    "client_id": s.youtube_client_id,
                    "client_secret": s.youtube_client_secret,
                    "refresh_token": token["refresh_token"],
                    "grant_type": "refresh_token",
                },
            )
        if resp.status_code >= 400:
            raise YouTubeAPIError(f"token refresh failed: HTTP {resp.status_code}")
        new = resp.json()
        token.update(new)
        token["obtained_at"] = time.time()
        self.tokens.save(token)
        return str(token["access_token"])

    def _headers(self) -> dict[str, str]:
        return {"authorization": f"Bearer {self.access_token()}"}

    def get(self, path: str, params: dict[str, Any], base: str = API_BASE) -> dict[str, Any]:
        with self._client() as client:
            resp = client.get(f"{base}/{path}", params=params, headers=self._headers())
        if resp.status_code >= 400:
            raise YouTubeAPIError(f"GET {path}: HTTP {resp.status_code}: {resp.text[:300]}")
        return resp.json()

    # ---- Channel identity --------------------------------------------------
    def my_channel(self) -> dict[str, Any]:
        data = self.get("channels", {"part": "id,snippet", "mine": "true"})
        items = data.get("items") or []
        if not items:
            raise YouTubeAPIError("no channel for the authorized account")
        return items[0]

    # ---- Upload ------------------------------------------------------------
    @staticmethod
    def build_video_resource(
        *,
        title: str,
        description: str,
        tags: list[str],
        category_id: str,
        language: str,
        privacy_status: str,
        publish_at: datetime | None,
        contains_synthetic_media: bool,
    ) -> dict[str, Any]:
        if publish_at is not None and privacy_status != "private":
            raise ValueError("publishAt requires privacyStatus=private")
        status: dict[str, Any] = {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(contains_synthetic_media),
        }
        if publish_at is not None:
            when = publish_at if publish_at.tzinfo else publish_at.replace(tzinfo=UTC)
            status["publishAt"] = when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "snippet": {
                "title": title[:100],
                "description": description[:5000],
                "tags": tags[:30],
                "categoryId": category_id,
                "defaultLanguage": language,
                "defaultAudioLanguage": language,
            },
            "status": status,
        }

    def start_upload(self, path: Path, resource: dict[str, Any]) -> str:
        """Create a resumable upload session; returns the session URI (store it to resume)."""
        size = path.stat().st_size
        headers = self._headers() | {
            "content-type": "application/json; charset=UTF-8",
            "x-upload-content-type": "video/mp4",
            "x-upload-content-length": str(size),
        }
        with self._client(timeout=120) as client:
            init = client.post(
                f"{UPLOAD_BASE}/videos",
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers=headers,
                json=resource,
            )
        if init.status_code >= 400 or "location" not in init.headers:
            raise YouTubeAPIError(f"upload init failed: HTTP {init.status_code}")
        return str(init.headers["location"])

    @staticmethod
    def _next_offset(resp: httpx.Response) -> int:
        rng = resp.headers.get("range")  # e.g. "bytes=0-1048575"
        if not rng:
            return 0
        return int(rng.rsplit("-", 1)[-1]) + 1

    def upload_video(
        self,
        path: Path,
        resource: dict[str, Any],
        *,
        session_url: str | None = None,
        on_session: Any = None,
        on_progress: Any = None,
        chunk_size: int = 8 * 1024 * 1024,
    ) -> str:
        """Chunked resumable upload. With ``session_url`` an interrupted upload continues
        from the byte the server last confirmed instead of starting over."""
        size = path.stat().st_size
        chunk_size = max(256 * 1024, chunk_size - chunk_size % (256 * 1024))
        offset = 0
        with self._client(timeout=600) as client:
            if session_url:
                probe = client.put(
                    session_url,
                    headers={"content-length": "0", "content-range": f"bytes */{size}"},
                )
                if probe.status_code in (200, 201):
                    return str(probe.json()["id"])
                if probe.status_code == 308:
                    offset = self._next_offset(probe)
                else:  # expired/invalid session: start a new one
                    session_url = None
            if not session_url:
                session_url = self.start_upload(path, resource)
                if on_session:
                    on_session(session_url)
            with path.open("rb") as fh:
                while True:
                    fh.seek(offset)
                    data = fh.read(chunk_size)
                    end = offset + len(data) - 1
                    resp = client.put(
                        session_url,
                        headers={
                            "content-type": "video/mp4",
                            "content-length": str(len(data)),
                            "content-range": f"bytes {offset}-{end}/{size}",
                        },
                        content=data,
                    )
                    if resp.status_code in (200, 201):
                        if on_progress:
                            on_progress(size)
                        return str(resp.json()["id"])
                    if resp.status_code != 308:
                        raise YouTubeAPIError(f"upload failed: HTTP {resp.status_code}")
                    offset = self._next_offset(resp)
                    if on_progress:
                        on_progress(offset)

    def cancel_schedule(self, video_id: str) -> dict[str, Any]:
        """Remove a scheduled publish (publishAt) and keep the video private.
        The current status is read first so other status fields are preserved.
        NOTE: verified only against mocks; confirm on a real channel before relying on it."""
        items = self.get("videos", {"part": "status", "id": video_id}).get("items", [])
        if not items:
            raise YouTubeAPIError(f"video {video_id} not found")
        status = dict(items[0].get("status") or {})
        status.pop("publishAt", None)
        status["privacyStatus"] = "private"
        for read_only in ("uploadStatus", "failureReason", "rejectionReason"):
            status.pop(read_only, None)
        with self._client() as client:
            resp = client.put(
                f"{API_BASE}/videos",
                params={"part": "status"},
                headers=self._headers() | {"content-type": "application/json"},
                json={"id": video_id, "status": status},
            )
        if resp.status_code >= 400:
            raise YouTubeAPIError(f"cancel schedule failed: HTTP {resp.status_code}")
        return dict(resp.json())

    def set_thumbnail(self, video_id: str, image: Path) -> None:
        with self._client() as client:
            resp = client.post(
                f"{UPLOAD_BASE}/thumbnails/set",
                params={"videoId": video_id},
                headers=self._headers() | {"content-type": "image/png"},
                content=image.read_bytes(),
            )
        if resp.status_code >= 400:
            raise YouTubeAPIError(f"thumbnail failed: HTTP {resp.status_code}")

    def upload_caption(self, video_id: str, srt: Path, language: str, name: str) -> None:
        boundary = uuid.uuid4().hex
        meta = json.dumps({"snippet": {"videoId": video_id, "language": language, "name": name}})
        body = (
            (
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n"
            ).encode()
            + srt.read_bytes()
            + f"\r\n--{boundary}--".encode()
        )
        with self._client() as client:
            resp = client.post(
                f"{UPLOAD_BASE}/captions",
                params={"part": "snippet", "uploadType": "multipart"},
                headers=self._headers()
                | {"content-type": f"multipart/related; boundary={boundary}"},
                content=body,
            )
        if resp.status_code >= 400:
            raise YouTubeAPIError(f"caption upload failed: HTTP {resp.status_code}")

    # ---- Competitor research (public data only) ------------------------------
    def channel_statistics(self, channel_ids: list[str]) -> list[dict[str, Any]]:
        data = self.get(
            "channels",
            {"part": "snippet,statistics,contentDetails", "id": ",".join(channel_ids[:50])},
        )
        return list(data.get("items") or [])

    def recent_uploads(self, uploads_playlist_id: str, max_results: int = 25) -> list[str]:
        data = self.get(
            "playlistItems",
            {
                "part": "contentDetails",
                "playlistId": uploads_playlist_id,
                "maxResults": max_results,
            },
        )
        return [i["contentDetails"]["videoId"] for i in data.get("items") or []]

    def videos(self, video_ids: list[str]) -> list[dict[str, Any]]:
        if not video_ids:
            return []
        data = self.get(
            "videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(video_ids[:50])}
        )
        return list(data.get("items") or [])
