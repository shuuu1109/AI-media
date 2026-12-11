"""Thumbnail (1280x720 PNG, < 2 MB) built with Pillow from licensed assets."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import OutputFile, Project
from app.providers.image import PALETTE, _wrap, load_font
from app.services.asset_manager import asset_path
from app.services.renderer import _record_output

WIDTH, HEIGHT = 1280, 720
MAX_BYTES = 2 * 1024 * 1024


def _background(session: Session, project: Project, language: str) -> Image.Image:
    assets = (project.scene_plan or {}).get("assets") or {}
    for entry in assets.values():
        if "shared" in entry:  # prefer a real licensed photo
            path = asset_path(session, entry["shared"])
            if path.exists():
                img = Image.open(path).convert("RGB")
                img = _cover(img)
                img = ImageEnhance.Brightness(img.filter(ImageFilter.GaussianBlur(2))).enhance(0.55)
                return img
    return Image.new("RGB", (WIDTH, HEIGHT), PALETTE["bg"])


def _cover(img: Image.Image) -> Image.Image:
    scale = max(WIDTH / img.width, HEIGHT / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1))
    left = (img.width - WIDTH) // 2
    top = (img.height - HEIGHT) // 2
    return img.crop((left, top, left + WIDTH, top + HEIGHT))


def make_thumbnail(session: Session, project: Project, language: str) -> OutputFile:
    meta = (project.video_metadata or {}).get(language) or {}
    title = meta.get("title") or project.title
    img = _background(session, project, language)
    draw = ImageDraw.Draw(img)
    font = load_font(74 if language == "ja" else 64)
    lines = _wrap(title, 14 if language == "ja" else 16)[:3]
    y = HEIGHT - 70 - 92 * len(lines)
    for line in lines:
        draw.text(
            (60, y), line, font=font, fill=PALETTE["text"], stroke_width=4, stroke_fill=(0, 0, 0)
        )
        y += 92
    draw.rectangle([0, 0, WIDTH, 14], fill=PALETTE["accent"])
    if project.contains_mock:
        draw.text((60, 40), "DEMO / NOT FOR PUBLICATION", font=load_font(40), fill=(230, 80, 80))
    out = get_settings().path("projects", str(project.id), "thumbnails") / f"{language}.png"
    img.save(out, format="PNG", optimize=True)
    if out.stat().st_size > MAX_BYTES:
        jpg = out.with_suffix(".jpg")
        img.save(jpg, format="JPEG", quality=88)
        out.unlink()
        out = jpg
    return _record_output(session, project, "thumbnail", language, Path(out))
