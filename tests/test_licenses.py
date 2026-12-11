from __future__ import annotations

import pytest

from app.services.license_checker import attribution_text, evaluate


@pytest.mark.parametrize("lic", ["Public domain", "PD-old-100", "CC0", "CC0 1.0"])
def test_public_domain_allowed(lic):
    d = evaluate({"license": lic})
    assert d.publication_allowed and d.license_verified and not d.attribution_required


def test_public_domain_with_restrictions_needs_review():
    d = evaluate({"license": "Public domain", "restrictions": "trademarked"})
    assert not d.publication_allowed


def test_cc_by_requires_attribution():
    meta = {
        "license": "CC BY 4.0",
        "original_title": "File:Tikal.jpg",
        "creator": "Jane",
        "license_url": "https://creativecommons.org/licenses/by/4.0",
        "source_url": "https://commons.wikimedia.org/x",
    }
    d = evaluate(meta)
    assert d.publication_allowed and d.attribution_required and d.commercial_use_allowed
    text = attribution_text(meta, d)
    assert "Jane" in text and "CC BY 4.0" in text and "creativecommons" in text


def test_share_alike_needs_human_review():
    d = evaluate({"license": "CC BY-SA 4.0"})
    assert d.share_alike and not d.publication_allowed


@pytest.mark.parametrize("lic", ["CC BY-NC 4.0", "CC BY-NC-SA 3.0", "cc-by-nc-nd-2.0"])
def test_non_commercial_rejected(lic):
    d = evaluate({"license": lic})
    assert d.commercial_use_allowed is False and not d.publication_allowed


def test_no_derivatives_rejected():
    d = evaluate({"license": "CC BY-ND 4.0"})
    assert d.modification_allowed is False and not d.publication_allowed


@pytest.mark.parametrize(
    "lic", [None, "", "Fair use", "All rights reserved", "Some custom license"]
)
def test_unknown_or_copyrighted_rejected(lic):
    assert not evaluate({"license": lic}).publication_allowed


def test_programmatic_and_ai_generated():
    assert evaluate({"origin": "programmatic"}).publication_allowed
    d = evaluate({"origin": "ai_generated"})
    assert d.publication_allowed and "開示" in d.notes
