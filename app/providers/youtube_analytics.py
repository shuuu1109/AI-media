"""YouTube Analytics API v2 (reports.query) for our own channel."""

from __future__ import annotations

from datetime import date
from typing import Any

from app.providers.youtube import YouTubeClient

ANALYTICS_BASE = "https://youtubeanalytics.googleapis.com/v2"
METRICS = "views,estimatedMinutesWatched,averageViewDuration,likes,comments,subscribersGained"
REVENUE_METRIC = "estimatedRevenue"


class YouTubeAnalyticsClient:
    def __init__(self, youtube: YouTubeClient | None = None) -> None:
        self.youtube = youtube or YouTubeClient()

    def daily_video_report(
        self, video_id: str, start: date, end: date, include_revenue: bool = False
    ) -> list[dict[str, Any]]:
        metrics = METRICS + ("," + REVENUE_METRIC if include_revenue else "")
        data = self.youtube.get(
            "reports",
            {
                "ids": "channel==MINE",
                "startDate": start.isoformat(),
                "endDate": end.isoformat(),
                "metrics": metrics,
                "dimensions": "day",
                "filters": f"video=={video_id}",
            },
            base=ANALYTICS_BASE,
        )
        headers = [h["name"] for h in data.get("columnHeaders", [])]
        return [dict(zip(headers, row, strict=False)) for row in data.get("rows") or []]
