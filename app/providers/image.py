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

    def estimate_cost(self) -> Decimal | None:
        return unit_price_jpy(f"openai_image:{self.model}", self.settings)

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
