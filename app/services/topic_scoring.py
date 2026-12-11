"""100-point topic scoring.

Default scoring is rule-based (no tokens). If ``use_ai`` is requested and an AI
provider is available, the economy-tier model can refine the subjective items.
Past analytics feed back as a bounded bonus on ``interest``.
"""

from __future__ import annotations

from typing import Any

from app.services.deduplication import tokens

WEIGHTS: dict[str, int] = {
    "interest": 20,
    "novelty": 15,
    "source_reliability": 20,
    "story": 15,
    "global_appeal": 10,
    "visual_potential": 10,
    "low_cost": 5,
    "evergreen": 5,
}

LABELS_JA = {
    "interest": "視聴者の興味を引く力",
    "novelty": "新規性",
    "source_reliability": "資料の信頼性",
    "story": "ストーリー性",
    "global_appeal": "海外展開適性",
    "visual_potential": "映像化適性",
    "low_cost": "制作費の低さ",
    "evergreen": "長期視聴需要",
}

_INTEREST_WORDS = {
    "mystery", "lost", "secret", "hidden", "discovery", "discovered", "ancient", "undeciphered",
    "謎", "発見", "失われた", "未解読", "秘密", "驚き", "意外",
}  # fmt: skip
_STORY_WORDS = {
    "collapse", "rise", "fall", "founder", "crisis", "war", "journey", "legend", "myth",
    "崩壊", "繁栄", "創業", "危機", "伝説", "神話", "物語", "転換",
}  # fmt: skip
_VISUAL_WORDS = {
    "pyramid", "temple", "city", "lidar", "map", "statue", "ruins", "shrine", "underwater",
    "ピラミッド", "神殿", "都市", "遺跡", "地図", "像", "神社", "水中",
}  # fmt: skip
_NEWS_WORDS = {"new", "2024", "2025", "2026", "latest", "recent", "lidar", "最新", "新た"}
_LOCAL_ONLY_WORDS = {"町内", "local council", "地方条例"}


def _hits(words: set[str], text: str) -> int:
    low = text.lower()
    return sum(1 for w in words if w in low)


def clamp(value: float, max_value: int) -> float:
    return round(max(0.0, min(float(max_value), value)), 1)


def score_topic(
    title: str,
    summary: str = "",
    *,
    trusted_source: bool = False,
    peer_reviewed: bool = False,
    source_count: int = 0,
    similarity_to_existing: float = 0.0,
    keyword_performance: dict[str, float] | None = None,
) -> dict[str, Any]:
    text = f"{title} {summary}"
    interest = 8 + 4 * _hits(_INTEREST_WORDS, text)
    if keyword_performance:
        toks = tokens(text)
        bonus = max((v for k, v in keyword_performance.items() if k in toks), default=0.0)
        interest += min(4.0, bonus)
    novelty = 15 * (1.0 - similarity_to_existing) * 0.7 + 3 * min(2, _hits(_NEWS_WORDS, text))
    reliability = 6 + (8 if peer_reviewed else 0) + (4 if trusted_source else 0)
    reliability += min(2, source_count)
    story = 6 + 3 * _hits(_STORY_WORDS, text)
    global_appeal = 8 - 4 * _hits(_LOCAL_ONLY_WORDS, text)
    visual = 4 + 2 * _hits(_VISUAL_WORDS, text)
    low_cost = 4 if _hits(_VISUAL_WORDS, text) else 3
    evergreen = 3 + (1 if _hits(_STORY_WORDS, text) else 0)
    raw = {
        "interest": interest,
        "novelty": novelty,
        "source_reliability": reliability,
        "story": story,
        "global_appeal": global_appeal,
        "visual_potential": visual,
        "low_cost": low_cost,
        "evergreen": evergreen,
    }
    breakdown = {k: clamp(v, WEIGHTS[k]) for k, v in raw.items()}
    return {"total": round(sum(breakdown.values()), 1), "breakdown": breakdown, "method": "rules"}


def merge_ai_scores(rule_result: dict[str, Any], ai_scores: dict[str, Any]) -> dict[str, Any]:
    """Average rule and AI scores per item, clamped to weights. Ignores unknown keys."""
    breakdown = dict(rule_result["breakdown"])
    for key, weight in WEIGHTS.items():
        if key in ai_scores:
            try:
                value = float(ai_scores[key])
            except (TypeError, ValueError):
                continue
            breakdown[key] = clamp((breakdown[key] + value) / 2, weight)
    return {
        "total": round(sum(breakdown.values()), 1),
        "breakdown": breakdown,
        "method": "rules+ai",
    }


def suggest_style(title: str, summary: str, allowed: list[str]) -> str:
    text = f"{title} {summary}".lower()
    preferences = []
    if _hits(_NEWS_WORDS, text):
        preferences.append("research_news")
    if any(w in text for w in ("mystery", "undeciphered", "謎", "未解読", "why", "なぜ")):
        preferences.append("investigation")
    if any(w in text for w in ("myth", "legend", "神話", "伝説", "伝承")):
        preferences.append("mythology")
    if any(w in text for w in ("vs", "compare", "比較")):
        preferences.append("comparison")
    if any(w in text for w in ("history of", "founder", "創業", "歴史")):
        preferences.append("timeline")
    for style in preferences:
        if style in allowed:
            return style
    return allowed[0] if allowed else "documentary"
