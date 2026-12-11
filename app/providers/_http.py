"""Polite synchronous HTTP helper for free research APIs."""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx

from app.config import get_settings


class PoliteClient:
    """httpx client with a minimum interval between requests and a fixed UA."""

    _lock = threading.Lock()
    _last_request: dict[str, float] = {}

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        sources = get_settings().sources_yaml
        self.timeout = float(sources.get("request_timeout_seconds", 20))
        self.min_interval = float(sources.get("min_interval_seconds", 1.0))
        self.user_agent = str(sources.get("user_agent", "AI-MEDIA-STUDIO/0.1"))
        self.transport = transport

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        host = httpx.URL(url).host
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last_request.get(host, 0.0))
            if wait > 0 and self.transport is None:
                time.sleep(wait)
            self._last_request[host] = time.monotonic()
        with httpx.Client(
            timeout=self.timeout,
            transport=self.transport,
            headers={"user-agent": self.user_agent},
            follow_redirects=True,
        ) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("unexpected JSON payload")
        return data
