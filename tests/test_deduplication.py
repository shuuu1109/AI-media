from __future__ import annotations

from app.services.deduplication import (
    dedupe_sentences,
    dedupe_sources,
    find_duplicate,
    fingerprint,
    normalize,
    similarity,
    tokens,
)


def test_normalize_and_tokens():
    assert normalize("  Ｍａｙａ　Civilization!! ") == "maya civilization"
    assert "maya" in tokens("The Maya civilization")
    assert "the" not in tokens("The Maya civilization")
    assert {"マヤ", "ヤ文", "文明"} <= tokens("マヤ文明")


def test_similarity_and_fingerprint():
    assert similarity("Maya LiDAR discovery", "maya lidar discovery") == 1.0
    assert similarity("Maya LiDAR discovery", "Kodak business history") < 0.3
    assert fingerprint("Lost city of the Maya") == fingerprint("the maya lost city of")
    assert similarity("マヤ文明の謎を証拠から検証する", "マヤ文明の謎を証拠で検証する") > 0.7


def test_find_duplicate():
    existing = [(1, "Göbekli Tepe: older than agriculture?"), (2, "Inside the Great Pyramid void")]
    res = find_duplicate("Gobekli Tepe older than agriculture", existing)
    assert res.best_match_id == 1 and res.overlap_warning
    res2 = find_duplicate("Nokia rubber boots to phones", existing)
    assert not res2.is_duplicate


def test_dedupe_sources_by_doi_url_title():
    items = [
        {"doi": "10.1/ABC", "title": "A"},
        {"doi": "10.1/abc", "title": "B"},
        {"url": "https://x.org/p/", "title": "C"},
        {"url": "https://x.org/p", "title": "D"},
        {"title": "Same title here"},
        {"title": "same  title HERE"},
        {"title": "Unique"},
    ]
    assert [i["title"] for i in dedupe_sources(items)] == ["A", "C", "Same title here", "Unique"]


def test_dedupe_sentences():
    assert dedupe_sentences(["A b c.", "a B c.", "d"]) == ["A b c.", "d"]
