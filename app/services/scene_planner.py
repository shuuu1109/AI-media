"""Rule-based scene planning (no AI by default).

Each script section becomes 1-3 scenes. Scene ids are shared by the Japanese
and English versions so visual assets are collected once and reused.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Claim, Project
from app.services.deduplication import tokens

EFFECTS = ["zoom_in", "pan_right", "zoom_out", "pan_left"]
TRANSITIONS = {"crossfade": 0.6, "fade": 0.5, "cut": 0.0}


def _query_for(section: dict[str, Any], project: Project) -> str:
    keywords = (project.topic.keywords if project.topic else []) or []
    for suggestion in section.get("visual_suggestions", []) or []:
        if suggestion and len(suggestion) > 3 and "card" not in suggestion:
            return f"{keywords[0] if keywords else ''} {suggestion}".strip()[:120]
    return (keywords[0] if keywords else project.title)[:120]


def plan_scenes(session: Session, project: Project) -> dict[str, Any]:
    settings = get_settings()
    style = settings.styles.get(project.style, {})
    transition = TRANSITIONS.get(style.get("transition", "crossfade"), 0.5)
    claims = {c.claim_key: c for c in project.claims}
    scenes: list[dict[str, Any]] = []
    sections = (project.script or {}).get("sections", [])
    for idx, section in enumerate(sections):
        sid = section["id"]
        heading = section.get("heading") or project.title
        if idx == 0:
            scenes.append(
                {
                    "scene_id": f"{sid}-title",
                    "section_id": sid,
                    "visual_type": "card",
                    "card": {
                        "title": (project.script or {}).get("title", project.title),
                        "subtitle": (project.script or {}).get("hook", ""),
                    },
                    "effect": "zoom_in",
                    "weight": 1.0,
                }
            )
            continue
        section_claims: list[Claim] = [
            claims[c] for c in section.get("claim_ids", []) if c in claims
        ]
        scenes.append(
            {
                "scene_id": f"{sid}-a",
                "section_id": sid,
                "visual_type": "photo",
                "search_query": _query_for(section, project),
                "caption": heading,
                "effect": EFFECTS[idx % len(EFFECTS)],
                "weight": 2.0,
            }
        )
        for c in section_claims[:2]:
            scenes.append(
                {
                    "scene_id": f"{sid}-{c.claim_key}",
                    "section_id": sid,
                    "visual_type": "claim_card",
                    "card": {
                        "title": c.text[:80],
                        "subtitle": f"出典: {', '.join(c.supporting_source_ids) or '-'}",
                    },
                    "classification": c.classification,
                    "effect": "static",
                    "weight": 1.0,
                }
            )
    timeline = [e for e in (project.script or {}).get("timeline", []) or [] if isinstance(e, dict)]
    if len(timeline) >= 2 and len(sections) > 1:
        # own timeline graphic in the second section (shared asset for JA and EN layout)
        insert_at = next(
            (i for i, s in enumerate(scenes) if s["section_id"] == sections[1]["id"]), len(scenes)
        )
        scenes.insert(
            insert_at,
            {
                "scene_id": f"{sections[1]['id']}-timeline",
                "section_id": sections[1]["id"],
                "visual_type": "timeline",
                "events": timeline[:7],
                "effect": "static",
                "weight": 1.5,
            },
        )
    for scene in scenes:
        scene["keywords"] = sorted(tokens(scene.get("search_query", "") or ""))[:8]
    previous = project.scene_plan or {}
    plan = {
        "scenes": scenes,
        "transition_seconds": transition,
        "transition": style.get("transition", "crossfade"),
        "style": project.style,
        # manual scene->asset assignments survive re-planning
        "manual_assets": dict(previous.get("manual_assets") or {}),
    }
    project.scene_plan = plan
    return plan


def scene_durations(plan: dict[str, Any], section_durations: dict[str, float]) -> dict[str, float]:
    """Split each section's measured narration time across its scenes by weight."""
    by_section: dict[str, list[dict[str, Any]]] = {}
    for scene in plan.get("scenes", []):
        by_section.setdefault(scene["section_id"], []).append(scene)
    out: dict[str, float] = {}
    for sid, scenes in by_section.items():
        total = section_durations.get(sid, 0.0)
        weights = sum(float(s.get("weight", 1.0)) for s in scenes) or 1.0
        for s in scenes:
            out[s["scene_id"]] = round(total * float(s.get("weight", 1.0)) / weights, 3)
    return out
