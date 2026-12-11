"""Crossref REST API (free). Polite pool via mailto contact."""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.config import get_settings
from app.providers._http import PoliteClient

_TAG_RE = re.compile(r"<[^>]+>")


class CrossrefProvider:
    name = "crossref"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        cfg = get_settings().sources_yaml.get("apis", {}).get("crossref", {})
        self.base_url = cfg.get("base_url", "https://api.crossref.org")
        self.rows = int(cfg.get("rows", 10))
        self.client = PoliteClient(transport)
        self.mailto = get_settings().crossref_contact_email

    def search(self, query: str, rows: int | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "query.bibliographic": query,
            "rows": rows or self.rows,
            "select": "DOI,title,author,issued,container-title,publisher,abstract,URL,type",
        }
        if self.mailto:
            params["mailto"] = self.mailto
        data = self.client.get_json(f"{self.base_url}/works", params)
        items = data.get("message", {}).get("items", [])
        return [self._normalize(item) for item in items]

    @staticmethod
    def _normalize(item: dict[str, Any]) -> dict[str, Any]:
        title = (item.get("title") or [""])[0]
        authors = [
            " ".join(filter(None, [a.get("given"), a.get("family")])).strip()
            for a in item.get("author", []) or []
        ]
        parts = (item.get("issued", {}).get("date-parts") or [[None]])[0]
        published = "-".join(str(p) for p in parts if p) or None
        abstract = _TAG_RE.sub(" ", item.get("abstract") or "").strip()
        return {
            "provider": "crossref",
            "source_type": "paper",
            "title": title,
            "doi": item.get("DOI"),
            "url": item.get("URL")
            or (f"https://doi.org/{item['DOI']}" if item.get("DOI") else None),
            "authors": [a for a in authors if a],
            "published": published,
            "publisher": (item.get("container-title") or [item.get("publisher")])[0],
            "text": abstract,
            "peer_reviewed": item.get("type") in {"journal-article", "proceedings-article"},
        }
