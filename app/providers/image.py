"""Image generation.

* ``ProgrammaticImageProvider`` - free; draws title cards, timeline cards and
  claim-classification cards with Pillow. These are original works of this
  system, so their license is known.
* ``AIImageProvider`` - paid AI image generation. Disabled unless
  ``assets.ai_image_enabled`` is true, a model is configured and a *verified*
  unit price exists in pricing.yaml. All calls go through the budget service.
"""

from __future__ import annotations

import base64
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont

from app.config import Settings, get_settings
from app.providers.base import ProviderError, ProviderNotConfiguredError
from app.providers.pricing import unit_price_jpy

FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
]

PALETTE = {
    "bg": (18, 20, 28),
    "panel": (32, 36, 50),
    "accent": (214, 170, 92),
    "text": (240, 236, 226),
    "muted": (160, 160, 170),
}

CLASSIFICATION_COLORS = {
    "verified_fact": (70, 150, 90),
    "supported_theory": (70, 120, 180),
    "disputed_hypothesis": (200, 140, 50),
    "myth_or_tradition": (150, 90, 170),
    "unverified": (120, 120, 120),
    "incorrect": (190, 60, 60),
}


@lru_cache(maxsize=16)
def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


_UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’.,!?:;%&()\-]*\s*|\s+|.", re.S)


def _width(token: str) -> float:
    """Display width in 'full-width character' units (latin ~ half width)."""
    return sum(1.0 if ord(c) > 0x2E80 else 0.55 for c in token)


def _wrap(text: str, width_chars: int) -> list[str]:
    """Wrap mixed Japanese/English text without splitting latin words."""
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        line, used = "", 0.0
        for token in _UNIT_RE.findall(paragraph):
            w = _width(token.rstrip())
            if line and used + w > width_chars:
                lines.append(line.rstrip())
                line, used = "", 0.0
                token = token.lstrip()
            line += token
            used += _width(token)
        lines.append(line.rstrip())
    return lines


class ProgrammaticImageProvider:
    def card(
        self,
        output: Path,
        title: str,
        subtitle: str = "",
        width: int = 1920,
        height: int = 1080,
        badge: str | None = None,
        badge_color: tuple[int, int, int] | None = None,
        footer: str = "",
    ) -> Path:
        img = Image.new("RGB", (width, height), PALETTE["bg"])
        draw = ImageDraw.Draw(img)
        unit = min(width, height)
        margin = int(unit * 0.08)
        draw.rectangle(
            [margin // 2, margin // 2, width - margin // 2, height - margin // 2],
            outline=PALETTE["accent"],
            width=max(2, unit // 270),
        )
        title_font = load_font(max(12, int(unit * 0.075)))
        sub_font = load_font(max(10, int(unit * 0.042)))
        small_font = load_font(max(8, int(unit * 0.03)))
        chars = max(6, int((width - 2 * margin) / (unit * 0.075)))
        y = margin * 1.5
        if badge:
            bw = draw.textlength(badge, font=small_font) + unit * 0.04
            draw.rounded_rectangle(
                [margin, y, margin + bw, y + unit * 0.06],
                radius=int(unit * 0.015),
                fill=badge_color or PALETTE["accent"],
            )
            draw.text((margin + unit * 0.02, y + unit * 0.01), badge, font=small_font, fill="white")
            y += unit * 0.1
        for line in _wrap(title, chars)[:4]:
            draw.text((margin, y), line, font=title_font, fill=PALETTE["text"])
            y += unit * 0.095
        y += unit * 0.02
        for line in _wrap(subtitle, int(chars * 1.6))[:6]:
            draw.text((margin, y), line, font=sub_font, fill=PALETTE["muted"])
            y += unit * 0.058
        if footer:
            draw.text(
                (margin, height - margin * 1.3),
                footer[:120],
                font=small_font,
                fill=PALETTE["muted"],
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        img.save(output, format="PNG", optimize=True)
        return output

    def timeline(
        self,
        output: Path,
        title: str,
        events: list[dict[str, str]],
        width: int = 1920,
        height: int = 1080,
        footer: str = "",
    ) -> Path:
        """Original timeline graphic (own work) from [{"year": ..., "label": ...}]."""
        img = Image.new("RGB", (width, height), PALETTE["bg"])
        draw = ImageDraw.Draw(img)
        unit = min(width, height)
        margin = int(unit * 0.08)
        title_font = load_font(max(12, int(unit * 0.06)))
        year_font = load_font(max(10, int(unit * 0.04)))
        label_font = load_font(max(8, int(unit * 0.032)))
        draw.text((margin, margin), title[:60], font=title_font, fill=PALETTE["text"])
        events = events[:7]
        axis_y = int(height * 0.55)
        draw.line([margin, axis_y, width - margin, axis_y], fill=PALETTE["accent"], width=4)
        n = max(1, len(events))
        step = (width - 2 * margin) / n
        label_chars = max(4, int(step / (unit * 0.032)) - 1)
        for i, ev in enumerate(events):
            x = int(margin + step * (i + 0.5))
            r = max(4, unit // 90)
            draw.ellipse([x - r, axis_y - r, x + r, axis_y + r], fill=PALETTE["accent"])
            year = str(ev.get("year", ""))[:12]
            yw = draw.textlength(year, font=year_font)
            draw.text((x - yw / 2, axis_y - unit * 0.09), year, font=year_font, fill="white")
            y = axis_y + unit * 0.04
            for line in _wrap(str(ev.get("label", "")), label_chars)[:4]:
                lw = draw.textlength(line, font=label_font)
                draw.text((x - lw / 2, y), line, font=label_font, fill=PALETTE["muted"])
                y += unit * 0.045
        if footer:
            small = load_font(max(8, int(unit * 0.03)))
            draw.text((margin, height - margin), footer[:120], font=small, fill=PALETTE["muted"])
        output.parent.mkdir(parents=True, exist_ok=True)
        img.save(output, format="PNG", optimize=True)
        return output


def stamp_label(src: Path, output: Path, label: str) -> Path:
    """Burn a visible label (e.g. "AI再現イメージ") into the corner of an image so an AI
    reconstruction can never be mistaken for a photograph of the real site."""
    img = Image.open(src).convert("RGB")
    draw = ImageDraw.Draw(img)
    unit = min(img.size)
    font = load_font(max(12, int(unit * 0.035)))
    pad = int(unit * 0.015)
    tw = draw.textlength(label, font=font)
    box = [pad, pad, pad * 3 + tw, pad * 3 + int(unit * 0.035)]
    draw.rectangle(box, fill=(0, 0, 0))
    draw.text((pad * 2, pad * 1.6), label, font=font, fill=(255, 220, 120))
    output.parent.mkdir(parents=True, exist_ok=True)
    img.save(output, format="PNG")
    return output


def font_supports(text: str, size: int = 40) -> bool:
    """True if the loaded font renders every non-space character of ``text`` with a
    real glyph (not the .notdef "tofu" box). Used by the subtitle font check."""
    font = load_font(size)
    if not isinstance(font, ImageFont.FreeTypeFont):
        return all(ord(c) < 128 for c in text)
    try:
        tofu = font.getmask("\uffff").getbbox()
        tofu_bytes = bytes(font.getmask("\uffff"))
    except Exception:  # noqa: BLE001 - font backend differences
        tofu, tofu_bytes = None, b""
    for ch in {c for c in text if not c.isspace()}:
        mask = font.getmask(ch)
        if mask.getbbox() is None:
            return False
        if tofu is not None and mask.getbbox() == tofu and bytes(mask) == tofu_bytes:
            return False
    return True


def active_font_path() -> str | None:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


class AIImageProvider:
    """OpenAI Images API (model from config/models.yaml: image_generation.model)."""

    def __init__(
        self, settings: Settings | None = None, transport: httpx.BaseTransport | None = None
    ) -> None:
        self.settings = settings or get_settings()
        cfg = self.settings.models_yaml.get("image_generation", {}) or {}
        self.model = cfg.get("model") or ""
        self.transport = transport

    def enabled(self) -> bool:
        assets = self.settings.section("assets")
        return bool(assets.get("ai_image_enabled")) and bool(self.model)

    def estimate_cost(self, size: str = "1536x1024") -> Decimal | None:
        """Per-resolution price first (``openai_image:<model>:<size>``), then a flat price.
        None (= unknown) blocks generation."""
        return unit_price_jpy(f"openai_image:{self.model}:{size}", self.settings) or unit_price_jpy(
            f"openai_image:{self.model}", self.settings
        )

    def generate(self, prompt: str, output: Path, size: str = "1536x1024") -> Path:
        if not self.enabled():
            raise ProviderNotConfiguredError("AI image generation is disabled")
        if not self.settings.openai_api_key:
            raise ProviderNotConfiguredError("OPENAI_API_KEY is not set")
        try:
            with httpx.Client(timeout=180, transport=self.transport) as client:
                resp = client.post(
                    "https://api.openai.com/v1/images/generations",
                    headers={"authorization": f"Bearer {self.settings.openai_api_key}"},
                    json={"model": self.model, "prompt": prompt, "size": size, "n": 1},
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(str(exc), billing_unknown=True) from exc
        if resp.status_code >= 400:
            raise ProviderError(
                f"image API HTTP {resp.status_code}", billing_unknown=resp.status_code >= 500
            )
        b64 = resp.json()["data"][0]["b64_json"]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(base64.b64decode(b64))
        return output
