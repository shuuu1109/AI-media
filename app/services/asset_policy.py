"""Asset priority, manual uploads and AI-image guard rails.

Priority (lower = preferred):
1 real_photo  2 public_domain  3 licensed_footage  4 own_map  5 own_timeline
6 own_graph   7 programmatic   8 ai_still          9 ai_video

* Real photographs of the site and AI reconstructions are always distinguished:
  AI images are stored with ai_generated=True and a visible "AI再現イメージ"
  label is burned into the frame used for rendering.
* Uploaded files are size/type limited, decoded with Pillow (not trusted by
  extension) and de-duplicated by SHA-256, so the same image is stored once and
  never generated twice.
"""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Asset, Project, utcnow
from app.providers.image import AIImageProvider, stamp_label
from app.services import license_checker, usage
from app.services.budget_manager import BudgetService
from app.services.cache import sha256_text

PRIORITY = {
    "real_photo": 1,
    "public_domain": 2,
    "licensed_footage": 3,
    "own_map": 4,
    "own_timeline": 5,
    "own_graph": 6,
    "programmatic": 7,
    "ai_still": 8,
    "ai_video": 9,
}
CATEGORY_LABELS = {
    "real_photo": "実写写真（商用利用可）",
    "public_domain": "パブリックドメイン",
    "licensed_footage": "ライセンス済み映像",
    "own_map": "自作地図",
    "own_timeline": "自作年表",
    "own_graph": "自作グラフ",
    "programmatic": "プログラム生成",
    "ai_still": "AI静止画（外部生成を含む）",
    "ai_video": "AI動画",
}
AI_CATEGORIES = {"ai_still", "ai_video"}
OWN_CATEGORIES = {"own_map", "own_timeline", "own_graph"}
AI_LABEL = {"ja": "AI再現イメージ", "en": "AI reconstruction"}

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_IMAGE_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
MIN_SIDE = 320


class AssetUploadError(ValueError):
    pass


class AIImageLimitError(RuntimeError):
    pass


@dataclass
class UploadResult:
    asset: Asset
    duplicate: bool


def sort_by_priority(assets: list[Asset]) -> list[Asset]:
    return sorted(assets, key=lambda a: PRIORITY.get(a.category, 99))


def upload_asset(
    session: Session,
    data: bytes,
    *,
    filename: str,
    category: str,
    actor: str,
    title: str = "",
    license_name: str = "",
    license_url: str = "",
    source_url: str = "",
    creator: str = "",
    ai_tool: str = "",
    ai_terms_confirmed: bool = False,
) -> UploadResult:
    if category not in PRIORITY:
        raise AssetUploadError("素材の種類が不正です")
    if category == "ai_video":
        raise AssetUploadError("AI動画は現在の運用方針で無効です")
    if category == "licensed_footage":
        raise AssetUploadError("動画素材のアップロードは未対応です（静止画のみ）")
    if not data:
        raise AssetUploadError("ファイルが空です")
    if len(data) > MAX_UPLOAD_BYTES:
        raise AssetUploadError(
            f"ファイルが大きすぎます（上限 {MAX_UPLOAD_BYTES // 1024 // 1024}MB）"
        )
    try:
        img = Image.open(io.BytesIO(data))
        fmt = img.format or ""
        img.verify()
        img = Image.open(io.BytesIO(data))
        size = img.size
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise AssetUploadError("画像として読み込めません（JPEG/PNG/WebPのみ）") from exc
    if fmt not in ALLOWED_IMAGE_FORMATS:
        raise AssetUploadError(f"対応していない画像形式です: {fmt or filename}")
    if min(size) < MIN_SIDE:
        raise AssetUploadError(f"画像が小さすぎます（{size[0]}x{size[1]}）")

    digest = sha256_text_bytes(data)
    existing = session.execute(select(Asset).where(Asset.sha256 == digest)).scalars().first()
    if existing is not None:
        return UploadResult(existing, True)

    ai = category in AI_CATEGORIES
    if ai:
        origin = "ai_generated"
    elif category in OWN_CATEGORIES:
        origin = "original"
    else:
        origin = "external"
    meta: dict[str, Any] = {
        "origin": origin,
        "license": license_name,
        "license_url": license_url or None,
        "source_url": source_url or None,
        "creator": creator or None,
        "original_title": title or filename,
        "asset_type": "image",
    }
    decision = license_checker.evaluate(meta)
    notes = decision.notes
    publication_allowed = decision.publication_allowed
    verified = decision.license_verified
    if ai:
        notes = f"外部AIで生成（ツール: {ai_tool or '未記入'}）"
        if not (ai_tool and ai_terms_confirmed):
            publication_allowed = False
            verified = False
            notes += " / 生成ツールの商用利用規約の確認が未完了のため使用不可"
    elif category == "public_domain" and decision.license not in {"Public domain", "CC0"}:
        publication_allowed = False
        notes = "パブリックドメイン/CC0 と確認できるライセンス表記が必要です"
    library = get_settings().path("assets", "uploads")
    ext = ALLOWED_IMAGE_FORMATS[fmt]
    stem = uuid.uuid4().hex
    original = library / f"{stem}{ext}"
    original.write_bytes(data)
    render_path = original
    label = ""
    if ai:
        label = AI_LABEL["ja"]
        render_path = stamp_label(original, library / f"{stem}.labelled.png", label)
    asset = Asset(
        asset_id=f"asset_{uuid.uuid4().hex[:12]}",
        asset_type="image",
        origin=origin,
        category=category,
        label=label,
        uploaded_by=actor,
        source_url=meta["source_url"],
        original_title=(title or filename)[:500],
        creator=meta["creator"],
        license=decision.license,
        license_url=meta["license_url"],
        commercial_use_allowed=decision.commercial_use_allowed,
        modification_allowed=decision.modification_allowed,
        attribution_required=decision.attribution_required,
        share_alike=decision.share_alike,
        attribution_text=license_checker.attribution_text(meta, decision),
        downloaded_at=utcnow(),
        sha256=digest,
        local_path=str(render_path),
        ai_generated=ai,
        license_verified=verified,
        publication_allowed=publication_allowed,
        license_notes=notes,
    )
    session.add(asset)
    session.flush()
    return UploadResult(asset, False)


def sha256_text_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def assign_to_scene(session: Session, project: Project, scene_id: str, asset_id: str) -> None:
    """Manual scene assignment. Shared by JA and EN (one asset for both versions)."""
    plan = dict(project.scene_plan or {})
    scene_ids = {s["scene_id"] for s in plan.get("scenes", [])}
    if scene_id not in scene_ids:
        raise AssetUploadError("シーンIDが見つかりません（先に映像構成を作成してください）")
    asset = session.execute(select(Asset).where(Asset.asset_id == asset_id)).scalar_one_or_none()
    if asset is None:
        raise AssetUploadError("素材が見つかりません")
    manual = dict(plan.get("manual_assets") or {})
    manual[scene_id] = asset_id
    plan["manual_assets"] = manual
    assets = dict(plan.get("assets") or {})
    assets[scene_id] = {"shared": asset_id}
    plan["assets"] = assets
    project.scene_plan = plan


def generate_ai_image(
    session: Session,
    project: Project,
    prompt: str,
    *,
    size: str = "1536x1024",
    provider: AIImageProvider | None = None,
    budget: BudgetService | None = None,
) -> Asset:
    """Paid AI still image with every guard: enabled flag, per-project count limit,
    verified per-resolution price, budget reservation, de-duplication by prompt."""
    settings = get_settings()
    provider = provider or AIImageProvider(settings)
    if not provider.enabled():
        raise AIImageLimitError("AI画像生成は無効です（assets.ai_image_enabled）")
    key = sha256_text(f"aiimg|{provider.model}|{size}|{prompt.strip()}")
    existing = (
        session.execute(select(Asset).where(Asset.sha256 == key, Asset.ai_generated.is_(True)))
        .scalars()
        .first()
    )
    if existing is not None:
        return existing  # identical request: reuse, never pay twice
    if project.ai_images >= settings.max_project_ai_images:
        raise AIImageLimitError(
            f"企画あたりのAI画像上限（{settings.max_project_ai_images}枚）に達しています"
        )
    cost = provider.estimate_cost(size)
    budget = budget or BudgetService(settings)
    session.commit()
    reservation = budget.reserve(
        project_id=project.id,
        category="image_generation",
        provider="openai_image",
        model=f"{provider.model}:{size}",
        task="ai_image",
        estimated_cost=cost,
    )
    out = settings.path("assets", "ai") / f"{key[:24]}.png"
    try:
        provider.generate(prompt, out, size)
    except Exception as exc:
        from app.providers.base import ProviderError

        if isinstance(exc, ProviderError) and exc.billing_unknown:
            budget.mark_reconciliation_required(reservation, str(exc))
        else:
            budget.release(reservation, str(exc))
        raise
    budget.settle(reservation, cost or Decimal("0"))
    labelled = stamp_label(out, out.with_suffix(".labelled.png"), AI_LABEL["ja"])
    project.ai_images += 1
    usage.record(
        session,
        "ai_image",
        1,
        engine=f"{provider.model}:{size}",
        paid=True,
        project_id=project.id,
        channel_id=project.channel_id,
    )
    asset = Asset(
        asset_id=f"asset_{uuid.uuid4().hex[:12]}",
        asset_type="image",
        origin="ai_generated",
        category="ai_still",
        label=AI_LABEL["ja"],
        original_title=prompt[:500],
        license="ai-generated",
        commercial_use_allowed=True,
        modification_allowed=True,
        attribution_required=False,
        share_alike=False,
        sha256=key,
        local_path=str(labelled),
        ai_generated=True,
        license_verified=True,
        publication_allowed=True,
        license_notes=f"AI生成（{provider.model}, {size}）。実在の遺跡写真ではありません",
    )
    session.add(asset)
    session.flush()
    return asset


def upload_path_ok(path: Path) -> bool:
    root = (get_settings().data_dir / "assets").resolve()
    return path.resolve().is_relative_to(root)
