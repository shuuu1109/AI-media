"""Long-form script generation (one quality-tier call) or manual import.

Manual import lets the operator write the script with a *subscription* chat
product (ChatGPT / Claude / Gemini apps - no API cost) and paste the JSON here.
Either way the script goes through the same validation and fact check.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project
from app.services.ai_gateway import AIGateway
from app.services.deduplication import similarity

CHARS_PER_SECOND = {"ja": 5.5, "en": 14.0}


class ScriptValidationError(ValueError):
    pass


def estimate_duration(text: str, language: str) -> float:
    return round(len(text) / CHARS_PER_SECOND.get(language, 10.0), 1)


def validate_script(data: dict[str, Any], valid_source_ids: set[str]) -> dict[str, Any]:
    errors: list[str] = []
    for key in ("title", "hook", "unique_angle", "viewer_takeaway"):
        if not str(data.get(key, "")).strip():
            errors.append(f"'{key}' is required")
    sections = data.get("sections")
    if not isinstance(sections, list) or not sections:
        errors.append("'sections' must be a non-empty list")
        sections = []
    seen_ids: set[str] = set()
    norm_sections = []
    for i, sec in enumerate(sections, start=1):
        if not isinstance(sec, dict):
            errors.append(f"section {i} must be an object")
            continue
        sid = str(sec.get("id") or f"sec{i}")
        if sid in seen_ids:
            errors.append(f"duplicate section id {sid}")
        seen_ids.add(sid)
        narration = str(sec.get("narration", "")).strip()
        if not narration:
            errors.append(f"section {sid} has no narration")
        bad = [s for s in sec.get("source_ids", []) or [] if s not in valid_source_ids]
        if bad:
            errors.append(f"section {sid} cites unknown sources {bad}")
        norm_sections.append(
            {
                "id": sid,
                "heading": str(sec.get("heading", "")),
                "narration": narration,
                "visual_suggestions": list(sec.get("visual_suggestions", []) or []),
                "claim_ids": [str(c) for c in sec.get("claim_ids", []) or []],
                "source_ids": list(sec.get("source_ids", []) or []),
            }
        )
    claims = data.get("claims")
    if not isinstance(claims, list) or not claims:
        errors.append("'claims' must list the factual claims made in the script")
        claims = []
    norm_claims = []
    claim_ids: set[str] = set()
    for i, c in enumerate(claims, start=1):
        if not isinstance(c, dict) or not str(c.get("text", "")).strip():
            errors.append(f"claim {i} needs text")
            continue
        cid = str(c.get("claim_id") or f"C{i}")
        if cid in claim_ids:
            errors.append(f"duplicate claim id {cid}")
        claim_ids.add(cid)
        src = [str(s) for s in c.get("source_ids", []) or []]
        unknown = [s for s in src if s not in valid_source_ids]
        if unknown:
            errors.append(f"claim {cid} cites unknown sources {unknown}")
        norm_claims.append(
            {
                "claim_id": cid,
                "text": str(c["text"]).strip(),
                "source_ids": src,
                "importance": "major" if c.get("importance") == "major" else "normal",
                "type_hint": c.get("type_hint"),
            }
        )
    if errors:
        raise ScriptValidationError("; ".join(errors))
    out = dict(data)
    out["sections"] = norm_sections
    out["claims"] = norm_claims
    out["narration"] = "\n".join(s["narration"] for s in norm_sections)
    out["estimated_duration_seconds"] = estimate_duration(out["narration"], "ja")
    out.setdefault("disclosure_requirements", [])
    out.setdefault("unresolved_questions", [])
    out.setdefault("metadata", {})
    return out


def past_titles(session: Session, project: Project, limit: int = 30) -> list[str]:
    rows = (
        session.execute(
            select(Project.title)
            .where(Project.channel_id == project.channel_id, Project.id != project.id)
            .order_by(Project.id.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return list(rows)


def _demo_script(project: Project) -> dict[str, Any]:
    summary = project.research_summary or {}
    sources = summary.get("sources", [])
    sections = [
        {
            "id": "sec1",
            "heading": "導入",
            "narration": f"【デモ】{project.title}。この動画はモックデータで作成されたデモであり、公開できません。",
            "visual_suggestions": ["title card"],
            "claim_ids": [],
            "source_ids": [],
        }
    ]
    claims = []
    n = 1
    for i, src in enumerate(sources, start=1):
        points = src.get("key_points", [])[:2]
        if not points:
            continue
        cids = []
        for point in points:
            cid = f"C{n}"
            claims.append(
                {
                    "claim_id": cid,
                    "text": point,
                    "source_ids": [src["source_id"]],
                    "importance": "major" if n == 1 else "normal",
                }
            )
            cids.append(cid)
            n += 1
        sections.append(
            {
                "id": f"sec{i + 1}",
                "heading": f"資料{src['source_id']}が示すこと",
                "narration": "資料によると、" + " ".join(points),
                "visual_suggestions": [src.get("title", "")],
                "claim_ids": cids,
                "source_ids": [src["source_id"]],
            }
        )
    sections.append(
        {
            "id": f"sec{len(sections) + 1}",
            "heading": "まとめ",
            "narration": "分かっていることと、まだ分かっていないことを区別して見てきました。",
            "visual_suggestions": ["summary card"],
            "claim_ids": [],
            "source_ids": [],
        }
    )
    return {
        "mock": True,
        "title": f"【デモ】{project.title}",
        "hook": "モックデータによるデモ台本です。",
        "unique_angle": "[DEMO] 資料ごとの主張を分類して比較する",
        "viewer_takeaway": "[DEMO] 事実・学説・伝承の違い",
        "differentiation": "[DEMO] 過去動画と異なる資料セットを使用",
        "sections": sections,
        "claims": claims,
        "source_ids": [s["source_id"] for s in sources],
        "unresolved_questions": ["[DEMO] 中心構造物の目的"],
        "disclosure_requirements": ["demo"],
        "metadata": {"description": "デモ動画（公開不可）", "tags": ["demo"]},
    }


def generate_script(
    session: Session, project: Project, gateway: AIGateway | None = None
) -> dict[str, Any]:
    settings = get_settings()
    gateway = gateway or AIGateway(settings)
    channel_cfg = project.channel.config or {}
    prompt_name = channel_cfg.get("script_prompt", "script_archaeology")
    valid_ids = {s.source_key for s in project.sources}
    style = settings.styles.get(project.style, {})
    payload = {
        "topic": project.title,
        "topic_summary": project.topic.summary if project.topic else "",
        "style": {"id": project.style, **style},
        "brand_concept": channel_cfg.get("brand_concept", ""),
        "research": [
            {
                k: s[k]
                for k in ("source_id", "title", "key_points", "dates", "limitations")
                if k in s
            }
            for s in (project.research_summary or {}).get("sources", [])
        ],
        "past_titles": past_titles(session, project),
        "target_duration_seconds": settings.video.get("target_duration_seconds", 600),
        "chars_per_second": CHARS_PER_SECOND["ja"],
        "language": "ja",
    }
    session.commit()  # the gateway writes through its own connections
    result = gateway.generate_sync(
        task="script_generation",
        prompt_name=prompt_name,
        data=payload,
        project_id=project.id,
        language="ja",
    )
    raw = _demo_script(project) if result.mock else result.data
    script = validate_script(raw, valid_ids)
    apply_script(session, project, script, mock=result.mock)
    return script


def apply_script(session: Session, project: Project, script: dict[str, Any], mock: bool) -> None:
    project.script = script
    project.unique_angle = str(script.get("unique_angle", ""))
    project.viewer_takeaway = str(script.get("viewer_takeaway", ""))
    project.differentiation = str(script.get("differentiation", ""))
    if mock:
        project.contains_mock = True
    others = past_titles(session, project, limit=100)
    probe = f"{script.get('title', '')} {project.unique_angle}"
    project.overlap_score = max((similarity(probe, t) for t in others), default=0.0)
    meta = dict(project.video_metadata or {})
    meta["ja"] = {
        "title": str(script.get("title", project.title))[:100],
        "description": str(
            (script.get("metadata") or {}).get("description", script.get("hook", ""))
        ),
        "tags": list((script.get("metadata") or {}).get("tags", []))[:15],
    }
    project.video_metadata = meta
