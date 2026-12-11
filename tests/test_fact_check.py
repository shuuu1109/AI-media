from __future__ import annotations

from app.database import session_scope
from app.models import Project, Source
from app.services.fact_checker import ClaimType, _cap, evidence_check, human_review, run_fact_check
from tests.conftest import make_project


def _src(key, excerpt, publisher="Pub"):
    return Source(
        project_id=1,
        source_key=key,
        title=key,
        content_hash="x",
        excerpt=excerpt,
        publisher=publisher,
    )


SOURCES = {
    "S1": _src(
        "S1", "Airborne LiDAR surveys in 2023 revealed 41 previously unknown structures.", "J1"
    ),
    "S2": _src(
        "S2", "LiDAR surveys in 2023 revealed 41 previously unknown structures near the site.", "J2"
    ),
    "S3": _src(
        "S3", "Local tradition holds that the city was abandoned after a great flood.", "J3"
    ),
    "S4": _src(
        "S4", "Researchers argue the causeways indicate centralized planning; dating is uncertain."
    ),
}


def test_no_source_is_unverified():
    r = evidence_check({"text": "Something happened.", "source_ids": []}, SOURCES)
    assert r["classification"] == ClaimType.UNVERIFIED


def test_unknown_source_is_unverified():
    r = evidence_check({"text": "x", "source_ids": ["S99"]}, SOURCES)
    assert r["classification"] == ClaimType.UNVERIFIED


def test_number_not_in_source_is_unverified():
    r = evidence_check(
        {
            "text": "LiDAR surveys in 2023 revealed 410 previously unknown structures.",
            "source_ids": ["S1"],
        },
        SOURCES,
    )
    assert r["classification"] == ClaimType.UNVERIFIED
    assert "410" in r["explanation"]


def test_existence_of_source_is_not_support():
    r = evidence_check(
        {"text": "The pyramids were built by aliens.", "source_ids": ["S1"]}, SOURCES
    )
    assert r["classification"] == ClaimType.UNVERIFIED


def test_supported_claim_and_major_needs_two_sources():
    claim = {
        "text": "LiDAR surveys in 2023 revealed 41 previously unknown structures.",
        "source_ids": ["S1"],
        "importance": "normal",
    }
    assert evidence_check(claim, SOURCES)["classification"] == ClaimType.VERIFIED_FACT
    major = {**claim, "importance": "major"}
    assert evidence_check(major, SOURCES)["classification"] == ClaimType.SUPPORTED_THEORY
    major2 = {**major, "source_ids": ["S1", "S2"]}
    assert evidence_check(major2, SOURCES)["classification"] == ClaimType.VERIFIED_FACT


def test_myth_and_dispute_wording():
    myth = {
        "text": "Local tradition holds that the city was abandoned after a great flood.",
        "source_ids": ["S3"],
    }
    assert evidence_check(myth, SOURCES)["classification"] == ClaimType.MYTH_OR_TRADITION
    disputed = {
        "text": "Researchers argue the causeways indicate centralized planning.",
        "source_ids": ["S4"],
    }
    assert evidence_check(disputed, SOURCES)["classification"] == ClaimType.DISPUTED_HYPOTHESIS


def test_ai_cannot_upgrade():
    assert _cap(ClaimType.VERIFIED_FACT, ClaimType.UNVERIFIED) == ClaimType.UNVERIFIED
    assert _cap(ClaimType.INCORRECT, ClaimType.VERIFIED_FACT) == ClaimType.INCORRECT


def test_run_fact_check_blocks_and_human_review_persists():
    with session_scope() as s:
        p = make_project(s)
        s.add(
            Source(
                project_id=p.id,
                source_key="S1",
                title="t",
                content_hash="h",
                excerpt="Excavations between 1998 and 2004 recovered more than 300 inscribed objects.",
            )
        )
        p.script = {
            "claims": [
                {
                    "claim_id": "C1",
                    "text": "Excavations between 1998 and 2004 recovered more than 300 inscribed objects.",
                    "source_ids": ["S1"],
                    "importance": "normal",
                },
                {
                    "claim_id": "C2",
                    "text": "The city had a million inhabitants.",
                    "source_ids": ["S1"],
                },
            ]
        }
        pid = p.id
    with session_scope() as s:
        p = s.get(Project, pid)
        result = run_fact_check(s, p, use_ai=False)
        assert result["blocked"] == 1 and not result["passed"]
        c2 = next(c for c in p.claims if c.claim_key == "C2")
        human_review(s, c2, "disputed_hypothesis", "admin")
    with session_scope() as s:
        p = s.get(Project, pid)
        result = run_fact_check(s, p, use_ai=False)  # re-check keeps the human decision
        assert result["passed"]
        assert next(c for c in p.claims if c.claim_key == "C2").reviewed_by_human
