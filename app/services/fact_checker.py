"""Claim verification.

Layer 1 (always, no AI): evidence checks in Python
  * every claim must cite existing sources
  * numbers / years in the claim must appear in a cited source's excerpt
  * term overlap between claim and cited excerpts must reach a threshold
  * major claims need >=2 independent supporting sources to be "verified_fact"
Layer 2 (optional, one quality-tier call): AI comparison of claim vs excerpts.
The AI can never upgrade a claim beyond what Layer 1 allows.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from sqlalchemy.orm import Session

from app.models import Claim, Project, Source
from app.services.ai_gateway import AIGateway, AIUnavailableError
from app.services.deduplication import tokens
from app.services.research import numbers_in


class ClaimType(str, Enum):  # noqa: UP042 - explicit str mixin kept for JSON/templating
    VERIFIED_FACT = "verified_fact"
    SUPPORTED_THEORY = "supported_theory"
    DISPUTED_HYPOTHESIS = "disputed_hypothesis"
    MYTH_OR_TRADITION = "myth_or_tradition"
    UNVERIFIED = "unverified"
    INCORRECT = "incorrect"


CLAIM_LABELS_JA = {
    ClaimType.VERIFIED_FACT: "確認された事実",
    ClaimType.SUPPORTED_THEORY: "有力な学説",
    ClaimType.DISPUTED_HYPOTHESIS: "議論中の仮説",
    ClaimType.MYTH_OR_TRADITION: "神話・伝承",
    ClaimType.UNVERIFIED: "未検証情報",
    ClaimType.INCORRECT: "誤情報",
}

BLOCKING = {ClaimType.UNVERIFIED, ClaimType.INCORRECT}
RANK = [
    ClaimType.INCORRECT,
    ClaimType.UNVERIFIED,
    ClaimType.MYTH_OR_TRADITION,
    ClaimType.DISPUTED_HYPOTHESIS,
    ClaimType.SUPPORTED_THEORY,
    ClaimType.VERIFIED_FACT,
]
SUPPORT_THRESHOLD = 0.5

_THEORY_WORDS = (
    "hypothes",
    "argue",
    "suggest",
    "may ",
    "might",
    "theory",
    "説",
    "考えられ",
    "可能性",
)
_DISPUTE_WORDS = ("debate", "uncertain", "disputed", "unclear", "議論", "不明", "異論")
_MYTH_WORDS = ("tradition", "legend", "myth", "folklore", "伝承", "神話", "伝説", "言い伝え")


def is_publishable(classification: str) -> bool:
    return ClaimType(classification) not in BLOCKING


def _independence_key(source: Source) -> str:
    return (source.publisher or source.url or source.title or "").strip().lower()


def evidence_check(claim: dict[str, Any], sources: dict[str, Source]) -> dict[str, Any]:
    cited = [sources[s] for s in claim.get("source_ids", []) if s in sources]
    text = claim["text"]
    if not cited:
        return {
            "classification": ClaimType.UNVERIFIED,
            "supporting": [],
            "confidence": 0.0,
            "explanation": "出典が指定されていない、または存在しない出典を参照しています。",
        }
    claim_tokens = tokens(text)
    claim_numbers = numbers_in(text)
    supporting: list[Source] = []
    notes = []
    for src in cited:
        excerpt = src.excerpt or ""
        overlap = (len(claim_tokens & tokens(excerpt)) / len(claim_tokens)) if claim_tokens else 0
        missing_numbers = claim_numbers - numbers_in(excerpt)
        if overlap >= SUPPORT_THRESHOLD and not missing_numbers:
            supporting.append(src)
        else:
            reason = f"{src.source_key}: 一致率{overlap:.0%}"
            if missing_numbers:
                reason += f", 資料にない数値 {sorted(missing_numbers)}"
            notes.append(reason)
    if not supporting:
        return {
            "classification": ClaimType.UNVERIFIED,
            "supporting": [],
            "confidence": 0.1,
            "explanation": "引用資料が主張を直接裏付けていません。" + " / ".join(notes),
        }
    joined = " ".join(s.excerpt for s in supporting).lower() + " " + text.lower()
    if any(w in joined for w in _MYTH_WORDS):
        cls = ClaimType.MYTH_OR_TRADITION
    elif any(w in joined for w in _DISPUTE_WORDS):
        cls = ClaimType.DISPUTED_HYPOTHESIS
    elif any(w in joined for w in _THEORY_WORDS):
        cls = ClaimType.SUPPORTED_THEORY
    else:
        cls = ClaimType.VERIFIED_FACT
    independent = {_independence_key(s) for s in supporting}
    explanation = f"裏付け資料: {', '.join(s.source_key for s in supporting)}"
    if (
        cls == ClaimType.VERIFIED_FACT
        and claim.get("importance") == "major"
        and len(independent) < 2
    ):
        cls = ClaimType.SUPPORTED_THEORY
        explanation += "（重大な主張だが独立した資料が1件のみ。出典を明示して紹介）"
    confidence = min(0.95, 0.5 + 0.2 * len(independent))
    return {
        "classification": cls,
        "supporting": [s.source_key for s in supporting],
        "confidence": confidence,
        "explanation": explanation,
    }


def _cap(ai_cls: ClaimType, rule_cls: ClaimType) -> ClaimType:
    """AI may only keep or downgrade the rule-based classification."""
    return ai_cls if RANK.index(ai_cls) <= RANK.index(rule_cls) else rule_cls


def run_fact_check(
    session: Session, project: Project, gateway: AIGateway | None = None, use_ai: bool = True
) -> dict[str, Any]:
    script_claims = list((project.script or {}).get("claims", []))
    for extra in (project.script_en or {}).get("additional_claims_requiring_review", []) or []:
        script_claims.append({**extra, "importance": "normal", "origin": "localization"})
    sources = {s.source_key: s for s in project.sources}

    rule_results = {c["claim_id"]: evidence_check(c, sources) for c in script_claims}

    ai_results: dict[str, dict[str, Any]] = {}
    ai_used = False
    if use_ai and script_claims:
        gateway = gateway or AIGateway()
        session.commit()  # the gateway writes through its own connections
        try:
            res = gateway.generate_sync(
                task="fact_check",
                prompt_name="fact_check",
                data={
                    "claims": [
                        {
                            "claim_id": c["claim_id"],
                            "text": c["text"],
                            "source_ids": c.get("source_ids", []),
                        }
                        for c in script_claims
                    ],
                    "sources": [
                        {"source_id": s.source_key, "title": s.title, "excerpt": s.excerpt[:1200]}
                        for s in sources.values()
                    ],
                },
                project_id=project.id,
            )
            if not res.mock:
                ai_used = True
                for item in res.data.get("claims", []) or []:
                    if isinstance(item, dict) and item.get("claim_id"):
                        ai_results[str(item["claim_id"])] = item
        except AIUnavailableError:
            pass

    # Preserve human decisions across re-checks.
    human = {c.claim_key: c for c in project.claims if c.reviewed_by_human}
    for c in list(project.claims):
        if not c.reviewed_by_human:
            project.claims.remove(c)  # delete-orphan cascade
    session.flush()

    blocked = 0
    summary: dict[str, int] = {}
    for claim in script_claims:
        cid = claim["claim_id"]
        if cid in human:
            row = human[cid]
            row.text = claim["text"]
        else:
            rule = rule_results[cid]
            cls = rule["classification"]
            explanation = rule["explanation"]
            contradicting: list[str] = []
            revision = ""
            ai = ai_results.get(cid)
            if ai:
                try:
                    cls = _cap(ClaimType(ai.get("classification", "unverified")), cls)
                except ValueError:
                    cls = ClaimType.UNVERIFIED
                contradicting = [str(x) for x in ai.get("contradicting_source_ids", []) or []]
                if contradicting and cls == ClaimType.VERIFIED_FACT:
                    cls = ClaimType.DISPUTED_HYPOTHESIS
                explanation += f" / AI: {ai.get('explanation', '')}"
                revision = str(ai.get("recommended_revision", ""))
            row = Claim(
                project_id=project.id,
                claim_key=cid,
                text=claim["text"],
                classification=cls.value,
                supporting_source_ids=rule["supporting"],
                contradicting_source_ids=contradicting,
                confidence=rule["confidence"],
                explanation=explanation[:4000],
                recommended_revision=revision[:4000],
                importance=claim.get("importance", "normal"),
                publication_blocked=cls in BLOCKING,
            )
            project.claims.append(row)
        summary[row.classification] = summary.get(row.classification, 0) + 1
        if row.publication_blocked:
            blocked += 1
    session.flush()
    return {
        "claims": len(script_claims),
        "blocked": blocked,
        "by_classification": summary,
        "ai_used": ai_used,
        "passed": blocked == 0 and len(script_claims) > 0,
    }


def human_review(session: Session, claim: Claim, classification: str, actor: str) -> None:
    cls = ClaimType(classification)
    claim.classification = cls.value
    claim.publication_blocked = cls in BLOCKING
    claim.reviewed_by_human = True
    claim.explanation = (
        claim.explanation + f"\n[人間レビュー: {actor}] {CLAIM_LABELS_JA[cls]}"
    ).strip()
    session.flush()
