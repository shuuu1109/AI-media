"""Visual asset collection with license tracking.

Priority: reusable licensed photos in the local library -> Wikimedia Commons
(license metadata evaluated, unknown = rejected) -> programmatic cards drawn by
this system. AI images are used only if explicitly enabled and budgeted.
Photos are shared between the Japanese and English versions.
"""

from __future__ import annotations

import io
import logging
import uuid
from pathlib import Path
from typing import Any

import httpx
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Asset, Project, utcnow
from app.providers.image import CLASSIFICATION_COLORS, ProgrammaticImageProvider
from app.providers.wikimedia import WikimediaCommonsProvider
from app.services import license_checker
from app.services.cache import sha256_file
from app.services.fact_checker import CLAIM_LABELS_JA, ClaimType

log = logging.getLogger(__name__)

CLAIM_LABELS_EN = {
    ClaimType.VERIFIED_FACT: "Verified fact",
    ClaimType.SUPPORTED_THEORY: "Leading theory",
    ClaimType.DISPUTED_HYPOTHESIS: "Disputed hypothesis",
    ClaimType.MYTH_OR_TRADITION: "Myth / tradition",
    ClaimType.UNVERIFIED: "Unverified",
    ClaimType.INCORRECT: "Incorrect",
}

MAX_IMAGE_BYTES = 25 * 1024 * 1024


def register_asset(session: Session, path: Path, meta: dict[str, Any]) -> Asset:
    digest = sha256_file(path)
    existing = session.execute(select(Asset).where(Asset.sha256 == digest)).scalars().first()
    if existing is not None:
        return existing
    decision = license_checker.evaluate(meta)
    asset = Asset(
        asset_id=f"asset_{uuid.uuid4().hex[:12]}",
        asset_type=meta.get("asset_type", "image"),
        origin=meta.get("origin", "external"),
        source_url=meta.get("source_url"),
        original_title=meta.get("original_title"),
        creator=meta.get("creator"),
        license=decision.license,
        license_url=meta.get("license_url"),
        commercial_use_allowed=decision.commercial_use_allowed,
        modification_allowed=decision.modification_allowed,
        attribution_required=decision.attribution_required,
        share_alike=decision.share_alike,
        attribution_text=license_checker.attribution_text(meta, decision),
        downloaded_at=utcnow() if meta.get("origin") == "external" else None,
        sha256=digest,
        local_path=str(path),
        ai_generated=meta.get("origin") == "ai_generated",
        license_verified=decision.license_verified,
        publication_allowed=decision.publication_allowed,
        license_notes=decision.notes,
    )
    session.add(asset)
    session.flush()
    return asset


def find_library_asset(session: Session, keywords: list[str], exclude: set[str]) -> Asset | None:
    if not keywords:
        return None
    candidates = (
        session.execute(
            select(Asset).where(
                Asset.publication_allowed.is_(True),
                Asset.origin == "external",
                Asset.asset_type == "image",
            )
        )
        .scalars()
        .all()
    )
    best, best_score = None, 0
    for asset in candidates:
        if asset.asset_id in exclude or not asset.local_path or not Path(asset.local_path).exists():
            continue
        hay = f"{asset.original_title or ''} {asset.license_notes}".lower()
        score = sum(1 for k in keywords if k in hay)
        if score > best_score:
            best, best_score = asset, score
    return best


def fetch_commons_image(
    session: Session, query: str, transport: httpx.BaseTransport | None = None
) -> Asset | None:
    provider = WikimediaCommonsProvider(transport)
    try:
        results = provider.search_images(query)
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Commons search failed: %s", exc)
        return None
    library = get_settings().path("assets", "library")
    for item in results:
        meta = {**item, "origin": "external", "asset_type": "image"}
        decision = license_checker.evaluate(meta)
        if not decision.publication_allowed or not item.get("download_url"):
            continue
        if item.get("mime") not in {"image/jpeg", "image/png", "image/webp"}:
            continue
        try:
            data = provider.download(item["download_url"])
            img = Image.open(io.BytesIO(data))
            img.verify()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            log.warning("download failed: %s", exc)
            continue
        if len(data) > MAX_IMAGE_BYTES:
            continue
        ext = {"image/png": ".png", "image/webp": ".webp"}.get(item["mime"], ".jpg")
        path = library / f"{uuid.uuid4().hex}{ext}"
        path.write_bytes(data)
        meta["original_title"] = f"{item.get('original_title', '')} {query}"
        return register_asset(session, path, meta)
    return None


def _card_lang(scene: dict[str, Any], project: Project, lang: str) -> tuple[str, str, str | None]:
    card = scene.get("card") or {}
    badge = None
    if scene.get("visual_type") == "claim_card":
        cls = ClaimType(scene.get("classification", "unverified"))
        badge = CLAIM_LABELS_JA[cls] if lang == "ja" else CLAIM_LABELS_EN[cls]
        if lang == "en":
            return badge, card.get("subtitle", "").replace("出典", "Sources"), badge
        return card.get("title", ""), card.get("subtitle", ""), badge
    if lang == "en" and scene.get("visual_type") == "photo":
        # photo fallback card: use the English heading of the same scene/section
        en_sections = {x["id"]: x for x in (project.script_en or {}).get("sections", [])}
        heading = (en_sections.get(scene.get("section_id", "")) or {}).get("heading", "")
        return heading or (project.script_en or {}).get("title", ""), "", None
    if lang == "en" and scene.get("visual_type") == "card":
        en = project.script_en or {}
        return en.get("title", card.get("title", "")), en.get("hook", ""), None
    return card.get("title", ""), card.get("subtitle", ""), None


def collect_assets(
    session: Session,
    project: Project,
    languages: list[str] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    languages = languages or settings.languages
    painter = ProgrammaticImageProvider()
    width, height = settings.video["width"], settings.video["height"]
    card_dir = settings.path("projects", str(project.id), "cards")
    plan = dict(project.scene_plan or {})
    mapping: dict[str, dict[str, Any]] = {}
    used: set[str] = set()
    manual = dict(plan.get("manual_assets") or {})
    for scene in plan.get("scenes", []):
        sid = scene["scene_id"]
        if sid in manual:
            # operator's choice wins; one asset shared by every language
            mapping[sid] = {"shared": manual[sid]}
            used.add(manual[sid])
            continue
        if scene["visual_type"] == "timeline":
            per_lang = {}
            for lang in languages:
                title = "年表" if lang == "ja" else "Timeline"
                path = painter.timeline(
                    card_dir / f"{sid}-{lang}.png",
                    title,
                    [
                        {
                            "year": str(e.get("year", "")),
                            "label": str(
                                (e.get("label_en") if lang == "en" else None) or e.get("label", "")
                            ),
                        }
                        for e in scene.get("events", [])
                    ],
                    width,
                    height,
                    footer=project.channel.name_ja if lang == "ja" else project.channel.name_en,
                )
                asset = register_asset(
                    session,
                    path,
                    {"origin": "programmatic", "original_title": f"timeline {sid}"},
                )
                asset.category = "own_timeline"
                per_lang[lang] = asset.asset_id
            mapping[sid] = per_lang
            continue
        if scene["visual_type"] == "photo":
            asset = find_library_asset(session, scene.get("keywords", []), used)
            if asset is None and not settings.mock_mode:
                asset = fetch_commons_image(session, scene.get("search_query", ""), transport)
            if asset is not None:
                used.add(asset.asset_id)
                mapping[sid] = {"shared": asset.asset_id}
                continue
            # fallback: section heading card (original work)
            scene = {**scene, "card": {"title": scene.get("caption", ""), "subtitle": ""}}
        per_lang = {}
        for lang in languages:
            title, subtitle, badge = _card_lang(scene, project, lang)
            color = CLASSIFICATION_COLORS.get(scene.get("classification", ""), None)
            path = painter.card(
                card_dir / f"{sid}-{lang}.png",
                title,
                subtitle,
                width,
                height,
                badge=badge,
                badge_color=color,
                footer=project.channel.name_ja if lang == "ja" else project.channel.name_en,
            )
            asset = register_asset(
                session,
                path,
                {"origin": "programmatic", "original_title": title[:200], "asset_type": "image"},
            )
            per_lang[lang] = asset.asset_id
        mapping[sid] = per_lang
    plan["assets"] = mapping
    project.scene_plan = plan
    return mapping


def asset_path(session: Session, asset_id: str) -> Path:
    asset = session.execute(select(Asset).where(Asset.asset_id == asset_id)).scalar_one()
    return Path(asset.local_path or "")


def project_assets(session: Session, project: Project) -> list[Asset]:
    ids: set[str] = set()
    for entry in ((project.scene_plan or {}).get("assets") or {}).values():
        ids.update(str(v) for v in entry.values())
    if not ids:
        return []
    return list(session.execute(select(Asset).where(Asset.asset_id.in_(ids))).scalars().all())


def credits(session: Session, project: Project) -> list[str]:
    lines = []
    for asset in project_assets(session, project):
        if asset.attribution_text:
            lines.append(asset.attribution_text)
    return sorted(set(lines))
