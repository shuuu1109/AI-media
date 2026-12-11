from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.database import session_scope
from app.providers.base import AIProvider, GenerationRequest, GenerationResponse
from app.services.ai_gateway import AIGateway
from app.services.cache import FileCache, ai_cache_payload, cache_stats


def test_key_is_deterministic_and_order_independent(tmp_path):
    cache = FileCache(tmp_path)
    a = cache.make_key("ns", {"a": 1, "b": [1, 2]})
    b = cache.make_key("ns", {"b": [1, 2], "a": 1})
    assert a == b and len(a) == 64
    assert cache.make_key("other", {"a": 1, "b": [1, 2]}) != a


def test_set_get_roundtrip_and_invalid_keys(tmp_path):
    cache = FileCache(tmp_path)
    key = cache.make_key("ns", {"x": "日本語"})
    assert cache.get(key) is None
    cache.set(key, {"value": "日本語"})
    assert cache.get(key) == {"value": "日本語"}
    for bad in ("../etc/passwd", "A" * 64, "abc"):
        with pytest.raises(ValueError):
            cache.get(bad)
    assert not list(tmp_path.glob("tmp*"))  # temp files cleaned up


def test_corrupt_or_non_dict_entries_ignored(tmp_path):
    cache = FileCache(tmp_path)
    key = cache.make_key("ns", {})
    (tmp_path / f"{key}.json").write_text("{broken", encoding="utf-8")
    assert cache.get(key) is None
    (tmp_path / f"{key}.json").write_text("[1,2]", encoding="utf-8")
    assert cache.get(key) is None


def test_ai_cache_payload_includes_required_fields():
    base = dict(
        provider="p",
        model_id="m",
        model_version="1",
        prompt_version="v1",
        prompt="hi",
        language="ja",
        generation_settings={"t": 0.3},
        output_format="json",
    )
    payload = ai_cache_payload(**base)
    assert set(payload) == {
        "provider",
        "model_id",
        "model_version",
        "prompt_version",
        "input_sha256",
        "language",
        "generation_settings",
        "output_format",
    }
    assert ai_cache_payload(**{**base, "prompt_version": "v2"}) != payload
    assert ai_cache_payload(**{**base, "language": "en"}) != payload


class CountingProvider(AIProvider):
    name = "counting"

    def __init__(self):
        self.calls = 0

    def estimate_cost(self, request: GenerationRequest):
        return Decimal("0")

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        self.calls += 1
        return GenerationResponse(
            text=json.dumps({"ok": True}),
            provider="mock",
            model="mock-v1",
            input_tokens=0,
            output_tokens=0,
            cost_jpy=Decimal("0"),
        )


def test_gateway_cache_hit_skips_provider(settings):
    provider = CountingProvider()
    gw = AIGateway(settings, providers={"mock": provider})
    kwargs = dict(task="metadata", prompt_name="metadata", data={"title": "x"})
    first = gw.generate_sync(**kwargs)
    second = gw.generate_sync(**kwargs)
    assert provider.calls == 1
    assert not first.cached and second.cached
    with session_scope() as s:
        stats = cache_stats(s)
    assert stats["hits"] == 1 and stats["misses"] == 1 and stats["avoided_api_calls"] == 1
    gw.generate_sync(task="metadata", prompt_name="metadata", data={"title": "y"})
    assert provider.calls == 2
