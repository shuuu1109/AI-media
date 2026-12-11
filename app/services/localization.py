"""Japanese -> English adaptation (one economy-tier call; scene ids preserved)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import Project
from app.services.ai_gateway import AIGateway


class LocalizationError(ValueError):
    pass


def _demo_en(project: Project) -> dict[str, Any]:
    script = project.script or {}
    sections = [
        {
            "id": s["id"],
            "heading": f"Part {i}",
            "narration": f"[DEMO] English narration placeholder for section {s['id']}. "
            "This demo video was produced from mock data and must not be published.",
        }
        for i, s in enumerate(script.get("sections", []), start=1)
    ]
    title = project.topic.title_en if project.topic and project.topic.title_en else project.title
    return {
        "mock": True,
        "title": f"[DEMO] {title}",
        "description": "Demo video generated from mock data. Not for publication.",
        "hook": "[DEMO]",
        "sections": sections,
        "source_ids": script.get("source_ids", []),
        "tags": ["demo"],
        "additional_claims_requiring_review": [],
    }


def validate_localization(data: dict[str, Any], script: dict[str, Any]) -> dict[str, Any]:
    ja_ids = [s["id"] for s in script.get("sections", [])]
    sections = data.get("sections")
    if not isinstance(sections, list):
        raise LocalizationError("sections missing")
    en_ids = [str(s.get("id")) for s in sections if isinstance(s, dict)]
    if en_ids != ja_ids:
        raise LocalizationError(f"scene ids changed: {ja_ids} -> {en_ids}")
    if any(not str(s.get("narration", "")).strip() for s in sections):
        raise LocalizationError("empty narration in English script")
    valid_sources = set(script.get("source_ids", [])) | {
        sid for c in script.get("claims", []) for sid in c.get("source_ids", [])
    }
    extra = []
    for i, c in enumerate(data.get("additional_claims_requiring_review", []) or [], start=1):
        if isinstance(c, dict) and c.get("text"):
            extra.append(
                {
                    "claim_id": f"EN{i}",
                    "text": str(c["text"]),
                    "source_ids": [s for s in c.get("source_ids", []) or [] if s in valid_sources],
                }
            )
    out = dict(data)
    out["sections"] = [
        {"id": str(s["id"]), "heading": str(s.get("heading", "")), "narration": str(s["narration"])}
        for s in sections
    ]
    out["narration"] = "\n".join(s["narration"] for s in out["sections"])
    out["additional_claims_requiring_review"] = extra
    return out


def localize_to_english(
    session: Session, project: Project, gateway: AIGateway | None = None
) -> dict[str, Any]:
    gateway = gateway or AIGateway()
    script = project.script or {}
    payload = {
        "title": script.get("title"),
        "hook": script.get("hook"),
        "sections": [
            {"id": s["id"], "heading": s["heading"], "narration": s["narration"]}
            for s in script.get("sections", [])
        ],
        "claims": [
            {"claim_id": c["claim_id"], "text": c["text"]} for c in script.get("claims", [])
        ],
        "source_ids": script.get("source_ids", []),
    }
    session.commit()  # the gateway writes through its own connections
    res = gateway.generate_sync(
        task="localization",
        prompt_name="localization_en",
        data=payload,
        project_id=project.id,
        language="en",
    )
    data = _demo_en(project) if res.mock else res.data
    en = validate_localization(data, script)
    project.script_en = en
    meta = dict(project.video_metadata or {})
    meta["en"] = {
        "title": str(en.get("title", ""))[:100],
        "description": str(en.get("description", "")),
        "tags": list(en.get("tags", []) or [])[:15],
    }
    project.video_metadata = meta
    if res.mock:
        project.contains_mock = True
    return en
