"""Duplicate detection without AI: normalized fingerprints + similarity."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

DUPLICATE_THRESHOLD = 0.80
OVERLAP_WARNING_THRESHOLD = 0.50

_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")
_STOPWORDS = {
    "the", "a", "an", "of", "and", "or", "in", "on", "to", "for", "is", "are", "was",
    "were", "with", "by", "at", "from", "how", "why", "what", "new", "study",
    "の", "は", "が", "を", "に", "と", "で", "も", "な", "た", "だ", "か",
}  # fmt: skip


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = _PUNCT_RE.sub(" ", text)
    return _SPACE_RE.sub(" ", text).strip()


def _is_cjk(ch: str) -> bool:
    return ord(ch) >= 0x2E80


def tokens(text: str) -> set[str]:
    norm = normalize(text)
    result: set[str] = set()
    for word in norm.split(" "):
        if not word:
            continue
        cjk = "".join(c for c in word if _is_cjk(c))
        latin = "".join(c for c in word if not _is_cjk(c))
        if latin and latin not in _STOPWORDS and len(latin) > 1:
            result.add(latin)
        if cjk:
            if len(cjk) == 1:
                if cjk not in _STOPWORDS:
                    result.add(cjk)
            else:
                result.update(cjk[i : i + 2] for i in range(len(cjk) - 1))
    return result


def fingerprint(text: str) -> str:
    toks = tokens(text)
    basis = " ".join(sorted(toks)) if toks else "raw:" + normalize(text)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def similarity(a: str, b: str) -> float:
    """Blend of token Jaccard and character sequence ratio (0..1)."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq = SequenceMatcher(None, na, nb).ratio()
    jac = jaccard(tokens(a), tokens(b))
    return round(max(jac, 0.5 * jac + 0.5 * seq), 4)


@dataclass(frozen=True)
class DuplicateResult:
    is_duplicate: bool
    best_match_id: Any | None
    similarity: float
    overlap_warning: bool


def find_duplicate(
    candidate: str,
    existing: list[tuple[Any, str]],
    threshold: float = DUPLICATE_THRESHOLD,
) -> DuplicateResult:
    best_id, best = None, 0.0
    cand_fp = fingerprint(candidate)
    for item_id, text in existing:
        if fingerprint(text) == cand_fp:
            return DuplicateResult(True, item_id, 1.0, True)
        score = similarity(candidate, text)
        if score > best:
            best_id, best = item_id, score
    return DuplicateResult(
        is_duplicate=best >= threshold,
        best_match_id=best_id,
        similarity=best,
        overlap_warning=best >= OVERLAP_WARNING_THRESHOLD,
    )


def dedupe_sources(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove duplicate research results by DOI, URL or normalized title."""
    seen: set[str] = set()
    result = []
    for item in items:
        keys = []
        if item.get("doi"):
            keys.append("doi:" + str(item["doi"]).lower())
        if item.get("url"):
            keys.append("url:" + str(item["url"]).lower().rstrip("/"))
        if item.get("title"):
            keys.append("title:" + fingerprint(str(item["title"])))
        if any(k in seen for k in keys):
            continue
        seen.update(keys)
        result.append(item)
    return result


def dedupe_sentences(sentences: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for sentence in sentences:
        key = normalize(sentence)
        if key and key not in seen:
            seen.add(key)
            out.append(sentence)
    return out
