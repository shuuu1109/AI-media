"""YouTube Data API quota bookkeeping (units per Pacific-time day are what Google
counts; we track per local day, which is conservative enough for a small channel).

Unit costs come from settings.yaml ``publishing.quota``. They are marked
``verified: false`` until the operator checks Google's quota calculator; the
defaults are deliberately high (conservative) so the guard errs on the safe side.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project
from app.services import usage
from app.services.budget_manager import time_keys

DEFAULT_UNITS = {
    "videos.insert": 1600,
    "captions.insert": 400,
    "thumbnails.set": 50,
    "videos.update": 50,
    "videos.list": 1,
    "channels.list": 1,
    "playlistItems.list": 1,
    "search.list": 100,
}


class QuotaExceededError(RuntimeError):
    pass


def _cfg() -> dict[str, Any]:
    return dict(get_settings().section("publishing").get("quota") or {})


def daily_limit() -> int:
    return int(_cfg().get("daily_limit", 10000))


def unit_cost(operation: str) -> int:
    costs = dict(DEFAULT_UNITS)
    costs.update(_cfg().get("unit_costs") or {})
    return int(costs.get(operation, 100))


def estimate_project_units(project: Project) -> int:
    settings = get_settings()
    units = unit_cost("channels.list")
    for lang in settings.languages:
        outs = [o for o in project.outputs if o.language == lang]
        units += unit_cost("videos.insert") * len(
            [o for o in outs if o.kind in {"video", "shorts"}]
        )
        if any(o.kind == "thumbnail" for o in outs):
            units += unit_cost("thumbnails.set")
        if any(o.kind == "subtitle" for o in outs):
            units += unit_cost("captions.insert")
    return units


def used_today(session: Session, channel_id: str | None = None) -> int:
    day, _ = time_keys()
    return int(usage.total(session, "yt_quota", day=day))


def ensure_available(session: Session, units: int, channel_id: str | None = None) -> None:
    used = used_today(session, channel_id)
    if used + units > daily_limit():
        raise QuotaExceededError(
            f"YouTube APIの1日の割り当て不足: 使用 {used} + 予定 {units} > 上限 {daily_limit()}"
            "（翌日に再実行してください）"
        )


def charge(
    session: Session, operation: str, channel_id: str | None, project_id: int | None
) -> None:
    usage.record(
        session,
        "yt_quota",
        unit_cost(operation),
        engine=operation,
        channel_id=channel_id,
        project_id=project_id,
    )


def summary(session: Session) -> dict[str, Any]:
    return {
        "used_today": used_today(session),
        "daily_limit": daily_limit(),
        "verified": bool(_cfg().get("verified", False)),
        "unit_costs": {k: unit_cost(k) for k in DEFAULT_UNITS},
    }
