"""Research collection and material compression.

1. Query free APIs (Crossref / OpenAlex); in mock mode use demo material.
2. Deduplicate results (DOI / URL / title).
3. Clean HTML, split into sentences, drop duplicates and low-relevance text.
4. Store a compact excerpt + an extractive structured summary per source.
   The excerpt is kept for audit; only summaries + short excerpts are ever
   sent to an AI model.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project, Source
from app.providers.crossref import CrossrefProvider
from app.providers.openalex import OpenAlexProvider
from app.services.cache import FileCache, sha256_text
from app.services.deduplication import dedupe_sentences, dedupe_sources, tokens

log = logging.getLogger(__name__)

MAX_EXCERPT_CHARS = 2500
MAX_SOURCES = 6

_SCRIPT_RE = re.compile(r"<(script|style|nav|header|footer|aside|form)[^>]*>.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_SENT_RE = re.compile(r"(?<=[.!?。！？])\s*")
_NUM_RE = re.compile(r"\d[\d,\.]*")


def clean_html(raw: str) -> str:
    text = _SCRIPT_RE.sub(" ", raw or "")
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_RE.split(text) if len(s.strip()) > 15]


def relevance(sentence: str, keywords: set[str]) -> float:
    toks = tokens(sentence)
    if not toks or not keywords:
        return 0.0
    return len(toks & keywords) / min(len(keywords), 8)


def compress(
    text: str, keywords: set[str], max_chars: int = MAX_EXCERPT_CHARS
) -> tuple[str, float]:
    """Keep relevant, non-duplicate sentences in original order."""
    sentences = dedupe_sentences(split_sentences(clean_html(text)))
    if not sentences:
        return "", 0.0
    scored = [(i, s, relevance(s, keywords)) for i, s in enumerate(sentences)]
    keep_n = max(3, len(sentences) // 2)
    keep = sorted(sorted(scored, key=lambda x: x[2], reverse=True)[:keep_n], key=lambda x: x[0])
    out, total = [], 0
    for _, sentence, _score in keep:
        if total + len(sentence) > max_chars:
            break
        out.append(sentence)
        total += len(sentence) + 1
    avg = sum(x[2] for x in keep) / len(keep)
    return " ".join(out), round(min(1.0, avg), 3)


def extractive_summary(excerpt: str, keywords: set[str], max_points: int = 5) -> dict[str, Any]:
    sentences = split_sentences(excerpt)
    ranked = sorted(sentences, key=lambda s: relevance(s, keywords), reverse=True)[:max_points]
    key_points = [s for s in sentences if s in ranked]
    dates = sorted({m for s in sentences for m in re.findall(r"\b(?:1[0-9]{3}|20[0-9]{2})\b", s)})
    limitations = [
        s
        for s in sentences
        if any(w in s.lower() for w in ("unclear", "uncertain", "debate", "未解明", "議論", "不明"))
    ][:3]
    return {
        "key_points": key_points,
        "dates": dates,
        "limitations": limitations,
        "method": "extractive",
    }


def is_trusted(url: str | None) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").lower()
    domains = get_settings().sources_yaml.get("trusted_domains") or []
    return any(host == d or host.endswith("." + d) for d in domains)


def is_blocked(url: str | None) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").lower()
    domains = get_settings().sources_yaml.get("blocked_domains") or []
    return any(host == d or host.endswith("." + d) for d in domains)


DEMO_LIBRARY: dict[str, list[dict[str, Any]]] = {
    "default": [
        {
            "title": "[DEMO] Survey report on the site",
            "publisher": "Demo Museum Journal",
            "text": (
                "The site was first documented by surveyors in 1902. "
                "Excavations between 1998 and 2004 recovered more than 300 inscribed objects. "
                "Radiocarbon dating places the earliest occupation around 2600 BCE. "
                "The purpose of the central structure remains a matter of debate among researchers. "
                "Navigation menu Home About Contact."
            ),
        },
        {
            "title": "[DEMO] LiDAR mapping of the surrounding landscape",
            "publisher": "Demo Journal of Archaeological Science",
            "text": (
                "Airborne LiDAR surveys in 2023 revealed 41 previously unknown structures. "
                "The structures are connected by raised causeways up to 3 kilometres long. "
                "Researchers argue that the causeways indicate centralized planning. "
                "Some scholars consider the dating of the causeways uncertain."
            ),
        },
        {
            "title": "[DEMO] Review of competing interpretations",
            "publisher": "Demo University Press",
            "text": (
                "Two main hypotheses explain the abandonment of the site. "
                "The drought hypothesis is supported by lake sediment cores. "
                "The trade-collapse hypothesis lacks direct archaeological evidence. "
                "Local tradition holds that the city was abandoned after a great flood."
            ),
        },
    ]
}


def _demo_results(project: Project) -> list[dict[str, Any]]:
    results = []
    for i, item in enumerate(DEMO_LIBRARY["default"]):
        results.append(
            {
                "provider": "mock",
                "source_type": "paper",
                "title": f"{item['title']} — {project.title[:60]}",
                "doi": None,
                "url": f"https://example.org/demo/{project.id}/{i + 1}",
                "authors": ["Demo Author"],
                "published": "2024",
                "publisher": item["publisher"],
                "text": item["text"],
                "peer_reviewed": True,
                "mock": True,
            }
        )
    return results


def search_sources(query: str, cache: FileCache | None = None) -> list[dict[str, Any]]:
    settings = get_settings()
    cache = cache or FileCache(settings.path("cache", "research"))
    key = cache.make_key("research_search", {"query": query, "v": 1})
    cached = cache.get(key)
    if cached is not None:
        return list(cached.get("items", []))
    items: list[dict[str, Any]] = []
    apis = settings.sources_yaml.get("apis") or {}
    if (apis.get("openalex") or {}).get("enabled", True):
        try:
            items.extend(OpenAlexProvider().search(query))
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("OpenAlex failed: %s", exc)
    if (apis.get("crossref") or {}).get("enabled", True):
        try:
            items.extend(CrossrefProvider().search(query))
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Crossref failed: %s", exc)
    cache.set(key, {"items": items})
    return items


def collect_research(session: Session, project: Project) -> list[Source]:
    settings = get_settings()
    keywords_list = list((project.topic.keywords if project.topic else []) or [])
    keywords = tokens(" ".join([project.title, *keywords_list]))
    if settings.mock_mode:
        raw = _demo_results(project)
    else:
        query = " ".join(keywords_list) or project.title
        raw = search_sources(query)
    raw = [r for r in dedupe_sources(raw) if not is_blocked(r.get("url")) and r.get("title")]

    for src in list(project.sources):
        project.sources.remove(src)
    session.flush()

    candidates = []
    for item in raw:
        body = item.get("text") or ""
        excerpt, rel = compress(body, keywords)
        if not excerpt and not item.get("mock"):
            # metadata-only records (no abstract) cannot support claims
            continue
        candidates.append((rel, item, excerpt))
    candidates.sort(key=lambda c: c[0], reverse=True)

    stored: list[Source] = []
    for idx, (rel, item, excerpt) in enumerate(candidates[:MAX_SOURCES], start=1):
        source = Source(
            project_id=project.id,
            source_key=f"S{idx}",
            source_type=item.get("source_type", "web"),
            provider=item.get("provider", "manual"),
            title=item["title"][:500],
            url=item.get("url"),
            doi=item.get("doi"),
            authors=[a for a in item.get("authors", []) if a][:10],
            published=item.get("published"),
            publisher=item.get("publisher"),
            trusted=is_trusted(item.get("url")) or bool(item.get("peer_reviewed")),
            peer_reviewed=bool(item.get("peer_reviewed")),
            content_hash=sha256_text(excerpt or item["title"]),
            excerpt=excerpt,
            summary=extractive_summary(excerpt, keywords),
            relevance=rel,
            contains_mock=bool(item.get("mock")),
        )
        project.sources.append(source)
        stored.append(source)
    session.flush()
    project.research_summary = {
        "sources": [
            {
                "source_id": s.source_key,
                "title": s.title,
                "publisher": s.publisher,
                "published": s.published,
                "key_points": s.summary.get("key_points", []),
                "dates": s.summary.get("dates", []),
                "limitations": s.summary.get("limitations", []),
            }
            for s in stored
        ],
        "keywords": sorted(keywords)[:30],
    }
    if any(s.contains_mock for s in stored):
        project.contains_mock = True
    return stored


def add_manual_source(
    session: Session,
    project: Project,
    *,
    title: str,
    url: str | None,
    text: str,
    publisher: str | None = None,
    published: str | None = None,
) -> Source:
    keywords = tokens(project.title)
    excerpt, rel = compress(text, keywords, max_chars=MAX_EXCERPT_CHARS)
    excerpt = excerpt or clean_html(text)[:MAX_EXCERPT_CHARS]
    next_idx = len(project.sources) + 1
    source = Source(
        project_id=project.id,
        source_key=f"S{next_idx}",
        source_type="manual",
        provider="manual",
        title=title[:500],
        url=url,
        publisher=publisher,
        published=published,
        trusted=is_trusted(url),
        content_hash=sha256_text(excerpt),
        excerpt=excerpt,
        summary=extractive_summary(excerpt, keywords),
        relevance=rel,
    )
    project.sources.append(source)
    session.flush()
    return source


def numbers_in(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUM_RE.findall(text or "")}
