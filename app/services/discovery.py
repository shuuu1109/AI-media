"""Topic discovery (no AI): OpenAlex/Crossref recent research + configured RSS.

In mock mode, deterministic demo candidates are produced instead of network
calls. Every candidate is deduplicated and scored before it is stored.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET  # noqa: S405 - feeds parsed with expat (>=2.4.1 guards)
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Channel, Project, Topic
from app.providers.openalex import OpenAlexProvider
from app.services import analytics as analytics_service
from app.services.deduplication import find_duplicate, fingerprint
from app.services.topic_scoring import score_topic

log = logging.getLogger(__name__)

DEMO_ANGLES = [
    ("{t}：最新研究で何が分かったのか", "{t}: What New Research Actually Shows"),
    ("{t}の謎を証拠から検証する", "Testing the Mystery of {t} Against the Evidence"),
    ("{t}はなぜ誤解されてきたのか", "Why {t} Has Been Misunderstood"),
]


def _rss_items(url: str, transport: httpx.BaseTransport | None = None) -> list[dict[str, Any]]:
    ua = get_settings().sources_yaml.get("user_agent", "AI-MEDIA-STUDIO/0.1")
    with httpx.Client(timeout=20, transport=transport, headers={"user-agent": ua}) as client:
        resp = client.get(url)
        resp.raise_for_status()
    if b"<!ENTITY" in resp.content[:4096]:
        raise ValueError("feeds with DTD entities are rejected")
    root = ET.fromstring(resp.content)  # noqa: S314 - entity declarations rejected above
    items = []
    for item in root.iter():
        tag = item.tag.split("}")[-1]
        if tag not in {"item", "entry"}:
            continue
        title = link = summary = ""
        for child in item:
            ctag = child.tag.split("}")[-1]
            if ctag == "title":
                title = (child.text or "").strip()
            elif ctag == "link":
                link = (child.get("href") or child.text or "").strip()
            elif ctag in {"description", "summary"}:
                summary = (child.text or "").strip()[:1000]
        if title:
            items.append({"title": title, "summary": summary, "url": link, "source_kind": "rss"})
    return items


def _demo_candidates(channel: Channel) -> list[dict[str, Any]]:
    topics = (channel.config or {}).get("topics") or []
    out = []
    for i, topic in enumerate(topics[:6]):
        ja, en = DEMO_ANGLES[i % len(DEMO_ANGLES)]
        out.append(
            {
                "title": ja.format(t=topic),
                "title_en": en.format(t=topic),
                "summary": f"[DEMO] {topic} に関するデモ企画。モックデータのため公開不可。",
                "keywords": [topic],
                "url": None,
                "source_kind": "mock",
                "mock": True,
            }
        )
    return out


def _research_candidates(channel: Channel, per_topic: int = 2) -> list[dict[str, Any]]:
    provider = OpenAlexProvider()
    out = []
    for topic in ((channel.config or {}).get("topics") or [])[:5]:
        try:
            works = provider.search(
                f"{topic} archaeology" if channel.id == "archaeology" else topic, per_page=per_topic
            )
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("OpenAlex search failed for %s: %s", topic, exc)
            continue
        for w in works:
            if not w.get("title"):
                continue
            out.append(
                {
                    "title": w["title"],
                    "title_en": w["title"],
                    "summary": (w.get("text") or "")[:800],
                    "keywords": [topic],
                    "url": w.get("url"),
                    "source_kind": "openalex",
                    "peer_reviewed": w.get("peer_reviewed", False),
                }
            )
    return out


def discover_topics(session: Session, channel_id: str, limit: int = 10) -> list[Topic]:
    settings = get_settings()
    channel = session.get(Channel, channel_id)
    if channel is None:
        raise LookupError(f"channel {channel_id} not found")
    if not channel.enabled:
        raise PermissionError(f"channel {channel_id} is disabled")

    if settings.mock_mode:
        candidates = _demo_candidates(channel)
    else:
        candidates = _research_candidates(channel)
        for feed in (settings.sources_yaml.get("rss") or {}).get(channel_id, []) or []:
            try:
                candidates.extend(_rss_items(feed))
            except (httpx.HTTPError, ET.ParseError, ValueError) as exc:
                log.warning("RSS failed %s: %s", feed, exc)

    existing_topics = session.execute(
        select(Topic.id, Topic.title).where(Topic.channel_id == channel_id)
    ).all()
    existing_projects = session.execute(
        select(Project.id, Project.title).where(Project.channel_id == channel_id)
    ).all()
    corpus: list[tuple[Any, str]] = [(f"t{r.id}", r.title) for r in existing_topics] + [
        (f"p{r.id}", r.title) for r in existing_projects
    ]
    perf = analytics_service.keyword_performance(session, channel_id)
    created: list[Topic] = []
    for cand in candidates:
        if len(created) >= limit:
            break
        dup = find_duplicate(cand["title"], corpus)
        scoring = score_topic(
            cand["title"],
            cand.get("summary", ""),
            trusted_source=cand.get("source_kind") in {"openalex", "crossref"},
            peer_reviewed=bool(cand.get("peer_reviewed")),
            source_count=1 if cand.get("url") else 0,
            similarity_to_existing=dup.similarity,
            keyword_performance=perf,
        )
        dup_of = None
        if (
            dup.is_duplicate
            and isinstance(dup.best_match_id, str)
            and dup.best_match_id.startswith("t")
        ):
            dup_of = int(dup.best_match_id[1:])
        topic = Topic(
            channel_id=channel_id,
            title=cand["title"][:300],
            title_en=(cand.get("title_en") or "")[:300] or None,
            summary=cand.get("summary", ""),
            keywords=cand.get("keywords", []),
            source_kind=cand.get("source_kind", "manual"),
            source_url=cand.get("url"),
            fingerprint=fingerprint(cand["title"]),
            status="duplicate" if dup.is_duplicate else "new",
            score_total=scoring["total"],
            score_breakdown=scoring["breakdown"],
            duplicate_of_id=dup_of,
            similarity=dup.similarity,
            contains_mock=bool(cand.get("mock")),
        )
        session.add(topic)
        corpus.append((f"new{len(created)}", topic.title))
        created.append(topic)
    session.flush()
    return created
