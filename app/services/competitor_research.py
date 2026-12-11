"""Competitor channel research using only public YouTube Data API fields.

Revenue, retention and CTR of other channels are NOT available through the
API and are never shown or estimated as if they were measured values.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import CompetitorChannel, CompetitorVideo
from app.services.deduplication import tokens

_DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")

STYLE_HINTS = {
    "documentary": ["documentary", "ドキュメンタリー", "full"],
    "investigation": ["mystery", "謎", "why", "なぜ", "解明"],
    "timeline": ["history of", "歴史", "timeline"],
    "comedy": ["funny", "面白", "爆笑"],
    "comparison": ["vs", "比較"],
}


def parse_iso_duration(value: str | None) -> int | None:
    if not value:
        return None
    m = _DURATION_RE.fullmatch(value)
    if not m:
        return None
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).replace(tzinfo=None)


def analyze_videos(videos: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    """Compute relative growth (views/day vs channel median), cadence, themes, styles."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    rates = []
    for v in videos:
        pub = v.get("published_at")
        age_days = max(1.0, (now - pub).total_seconds() / 86400) if pub else None
        v["views_per_day"] = (
            (v["view_count"] / age_days) if (age_days and v.get("view_count") is not None) else None
        )
        if v["views_per_day"] is not None:
            rates.append(v["views_per_day"])
    median = statistics.median(rates) if rates else None
    for v in videos:
        v["relative_growth"] = (
            round(v["views_per_day"] / median, 2)
            if (median and v["views_per_day"] is not None)
            else None
        )
    dates = sorted(v["published_at"] for v in videos if v.get("published_at"))
    per_month = None
    if len(dates) >= 2:
        span_days = max(1.0, (dates[-1] - dates[0]).total_seconds() / 86400)
        per_month = round((len(dates) - 1) / span_days * 30, 1)
    top = sorted(videos, key=lambda v: v.get("relative_growth") or 0, reverse=True)[:5]
    counter: Counter[str] = Counter()
    for v in top:
        counter.update(t for t in tokens(v["title"]) if len(t) > 2)
    styles = Counter()
    for v in videos:
        low = v["title"].lower()
        for style, hints in STYLE_HINTS.items():
            if any(h in low for h in hints):
                styles[style] += 1
    return {
        "uploads_per_month": per_month,
        "popular_themes": [w for w, _ in counter.most_common(8)],
        "style_trends": [s for s, _ in styles.most_common(3)],
    }


def _demo_channel(youtube_channel_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    base = datetime(2026, 11, 1)
    titles = [
        "The Lost City Found by LiDAR", "Why the Indus Script Is Still Unread",
        "Göbekli Tepe: Older Than Agriculture?", "Inside the Great Pyramid's Void",
        "Nazca Lines: What the Drones Found",
    ]  # fmt: skip
    videos = [
        {
            "youtube_video_id": f"demo{youtube_channel_id[-4:]}{i}",
            "title": t,
            "published_at": base.replace(day=1 + i * 5),
            "view_count": 10000 * (i + 1) + (i * 3711) % 9000,
            "duration_seconds": 600 + i * 60,
        }
        for i, t in enumerate(titles)
    ]
    return {
        "title": f"[DEMO] Competitor {youtube_channel_id[-4:]}",
        "subscriber_count": 120000,
        "video_count": 240,
    }, videos


def refresh_competitor(
    session: Session, our_channel_id: str, youtube_channel_id: str, client: Any = None
) -> CompetitorChannel:
    settings = get_settings()
    mock = settings.mock_mode
    if mock:
        info, videos = _demo_channel(youtube_channel_id)
    else:
        if client is None:
            from app.providers.youtube import YouTubeClient

            client = YouTubeClient()
        items = client.channel_statistics([youtube_channel_id])
        if not items:
            raise LookupError("competitor channel not found")
        item = items[0]
        stats = item.get("statistics", {})
        info = {
            "title": item["snippet"]["title"],
            "subscriber_count": None
            if stats.get("hiddenSubscriberCount")
            else int(stats.get("subscriberCount", 0)),
            "video_count": int(stats.get("videoCount", 0)),
        }
        uploads = item["contentDetails"]["relatedPlaylists"]["uploads"]
        ids = client.recent_uploads(uploads)
        videos = [
            {
                "youtube_video_id": v["id"],
                "title": v["snippet"]["title"],
                "published_at": _parse_time(v["snippet"].get("publishedAt")),
                "view_count": int(v["statistics"]["viewCount"])
                if "viewCount" in v.get("statistics", {})
                else None,
                "duration_seconds": parse_iso_duration(v.get("contentDetails", {}).get("duration")),
            }
            for v in client.videos(ids)
        ]
    analysis = analyze_videos(videos)
    comp = session.execute(
        select(CompetitorChannel).where(CompetitorChannel.youtube_channel_id == youtube_channel_id)
    ).scalar_one_or_none()
    if comp is None:
        comp = CompetitorChannel(
            youtube_channel_id=youtube_channel_id, channel_id=our_channel_id, title=info["title"]
        )
        session.add(comp)
    comp.title = info["title"]
    comp.subscriber_count = info.get("subscriber_count")
    comp.video_count = info.get("video_count")
    comp.uploads_per_month = analysis["uploads_per_month"]
    comp.popular_themes = analysis["popular_themes"]
    comp.style_trends = analysis["style_trends"]
    comp.contains_mock = mock
    comp.fetched_at = datetime.now(UTC).replace(tzinfo=None)
    session.flush()
    for v in videos:
        row = session.execute(
            select(CompetitorVideo).where(CompetitorVideo.youtube_video_id == v["youtube_video_id"])
        ).scalar_one_or_none()
        if row is None:
            row = CompetitorVideo(
                competitor_id=comp.id, youtube_video_id=v["youtube_video_id"], title=v["title"]
            )
            session.add(row)
        row.title = v["title"]
        row.published_at = v.get("published_at")
        row.view_count = v.get("view_count")
        row.duration_seconds = v.get("duration_seconds")
        row.relative_growth = v.get("relative_growth")
    session.flush()
    return comp
