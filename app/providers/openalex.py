"""OpenAlex works search (free; optional API key)."""

from __future__ import annotations

from typing import Any

import httpx

from app.config import get_settings
from app.providers._http import PoliteClient


def reconstruct_abstract(inverted: dict[str, list[int]] | None) -> str:
    if not inverted:
        return ""
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted.items():
        positions.extend((i, word) for i in idxs)
    return " ".join(word for _, word in sorted(positions))


class OpenAlexProvider:
    name = "openalex"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        s = get_settings()
        cfg = s.sources_yaml.get("apis", {}).get("openalex", {})
        self.base_url = cfg.get("base_url", "https://api.openalex.org")
        self.per_page = int(cfg.get("per_page", 10))
        self.api_key = s.openalex_api_key
        self.mailto = s.crossref_contact_email
        self.client = PoliteClient(transport)

    def search(self, query: str, per_page: int | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"search": query, "per-page": per_page or self.per_page}
        if self.api_key:
            params["api_key"] = self.api_key
        if self.mailto:
            params["mailto"] = self.mailto
        data = self.client.get_json(f"{self.base_url}/works", params)
        return [self._normalize(w) for w in data.get("results", [])]

    @staticmethod
    def _normalize(work: dict[str, Any]) -> dict[str, Any]:
        doi = work.get("doi")
        if doi and doi.startswith("https://doi.org/"):
            doi = doi[len("https://doi.org/") :]
        source = ((work.get("primary_location") or {}).get("source") or {}).get("display_name")
        return {
            "provider": "openalex",
            "source_type": "paper",
            "title": work.get("display_name") or work.get("title") or "",
            "doi": doi,
            "url": work.get("doi") or work.get("id"),
            "authors": [
                (a.get("author") or {}).get("display_name", "")
                for a in work.get("authorships", []) or []
            ],
            "published": work.get("publication_date"),
            "publisher": source,
            "text": reconstruct_abstract(work.get("abstract_inverted_index")),
            "peer_reviewed": work.get("type") in {"article", "journal-article"},
            "cited_by_count": work.get("cited_by_count", 0),
        }
