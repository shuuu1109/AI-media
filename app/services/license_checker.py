"""License evaluation for media assets.

Unknown license => never publishable. NC licenses are rejected (monetized
channel). ND licenses are rejected (we crop/zoom/overlay). Share-alike
licenses require a human review of the derivative-work conditions before use.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class LicenseDecision:
    license: str | None
    commercial_use_allowed: bool | None
    modification_allowed: bool | None
    attribution_required: bool | None
    share_alike: bool | None
    license_verified: bool
    publication_allowed: bool
    notes: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_CC_RE = re.compile(r"\bcc[\s-]*(by(?:[\s-]*(?:nc|nd|sa))*)[\s-]*([0-9.]+)?", re.I)


def _norm(value: str | None) -> str:
    return (value or "").strip()


def evaluate(meta: dict[str, Any]) -> LicenseDecision:
    lic = _norm(meta.get("license"))
    low = lic.lower()
    origin = meta.get("origin")

    if origin in {"programmatic", "original"}:
        return LicenseDecision(
            "original-work",
            True,
            True,
            False,
            False,
            True,
            True,
            "本システムが生成したオリジナル素材",
        )
    if origin == "ai_generated":
        return LicenseDecision(
            "ai-generated",
            True,
            True,
            False,
            False,
            True,
            True,
            "AI生成素材: 生成サービスの利用規約を確認済みであること。AI生成である旨を開示する。",
        )

    if not lic:
        return LicenseDecision(
            None, None, None, None, None, False, False, "ライセンス不明のため使用不可"
        )

    if low in {"public domain", "pd", "cc0", "cc0 1.0", "cc-zero", "pdm", "public domain mark"} or (
        low.startswith("pd-") or "public domain" in low or low.startswith("cc0")
    ):
        restrictions = _norm(meta.get("restrictions"))
        notes = "パブリックドメイン/CC0"
        if restrictions:
            notes += f"（追加制限あり要確認: {restrictions}）"
            return LicenseDecision(lic, True, True, False, False, True, False, notes)
        return LicenseDecision(lic, True, True, False, False, True, True, notes)

    m = _CC_RE.search(low)
    if m:
        parts = m.group(1).lower()
        nc = "nc" in parts
        nd = "nd" in parts
        sa = "sa" in parts
        if nc:
            return LicenseDecision(
                lic,
                False,
                not nd,
                True,
                sa,
                True,
                False,
                "非営利限定(NC)のため収益化チャンネルでは使用不可",
            )
        if nd:
            return LicenseDecision(
                lic,
                True,
                False,
                True,
                sa,
                True,
                False,
                "改変禁止(ND): ズーム・トリミング等を行うため使用不可",
            )
        if sa:
            return LicenseDecision(
                lic,
                True,
                True,
                True,
                True,
                True,
                False,
                "継承(SA): 二次利用条件の人間による確認が必要",
            )
        return LicenseDecision(
            lic,
            True,
            True,
            True,
            False,
            True,
            True,
            "CC BY: クレジット表記が必要（説明文に自動追記）",
        )

    if any(w in low for w in ("fair use", "copyrighted", "all rights reserved", "non-free")):
        return LicenseDecision(
            lic, False, False, None, None, True, False, "著作権保護素材のため使用不可"
        )

    return LicenseDecision(
        lic, None, None, None, None, False, False, f"未対応のライセンス表記: {lic}"
    )


def attribution_text(meta: dict[str, Any], decision: LicenseDecision) -> str | None:
    if not decision.attribution_required:
        return None
    title = _norm(meta.get("original_title")) or "Untitled"
    creator = _norm(meta.get("creator")) or "Unknown author"
    parts = [f'"{title}" by {creator}', decision.license or ""]
    if meta.get("license_url"):
        parts.append(str(meta["license_url"]))
    if meta.get("source_url"):
        parts.append(str(meta["source_url"]))
    if decision.modification_allowed:
        parts.append("(cropped/zoomed)")
    return " / ".join(p for p in parts if p)
