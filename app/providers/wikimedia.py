"""Wikimedia Commons image search with license metadata (extmetadata)."""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.config import get_settings
from app.providers._http import PoliteClient

_TAG_RE = re.compile(r"<[^>]+>")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = _TAG_RE.sub("", str(value)).strip()
    return text or None


class WikimediaCommonsProvider:
    name = "wikimedia_commons"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        cfg = get_settings().sources_yaml.get("apis", {}).get("wikimedia_commons", {})
        self.base_url = cfg.get("base_url", "https://commons.wikimedia.org/w/api.php")
        self.limit = int(cfg.get("limit", 10))
        self.client = PoliteClient(transport)
        self.transport = transport

    def search_images(self, query: str, limit: int | None = None) -> list[dict[str, Any]]:
        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": f"{query} filetype:bitmap",
            "gsrnamespace": 6,
            "gsrlimit": limit or self.limit,
            "prop": "imageinfo",
            "iiprop": "url|extmetadata|sha1|mime|size",
            "iiurlwidth": 1920,
        }
        data = self.client.get_json(self.base_url, params)
        pages = (data.get("query") or {}).get("pages") or {}
        results = []
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            meta = info.get("extmetadata") or {}

            def m(key: str, _meta: dict[str, Any] = meta) -> str | None:
                return _clean((_meta.get(key) or {}).get("value"))

            results.append(
                {
                    "provider": "wikimedia_commons",
                    "original_title": page.get("title"),
                    "source_url": info.get("descriptionurl"),
                    "download_url": info.get("thumburl") or info.get("url"),
                    "mime": info.get("mime"),
                    "creator": m("Artist"),
                    "credit": m("Credit"),
                    "license": m("LicenseShortName"),
                    "license_url": m("LicenseUrl"),
                    "usage_terms": m("UsageTerms"),
                    "attribution_required": m("AttributionRequired"),
                    "copyrighted": m("Copyrighted"),
                    "restrictions": m("Restrictions"),
                    "sha1": info.get("sha1"),
                }
            )
        return results

    def download(self, url: str) -> bytes:
        with httpx.Client(
            timeout=self.client.timeout,
            transport=self.transport,
            headers={"user-agent": self.client.user_agent},
            follow_redirects=True,
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()
            if len(resp.content) > 25 * 1024 * 1024:
                raise ValueError("asset too large")
            return resp.content
