"""Anthropic Messages API. Model id from ANTHROPIC_MODEL (verify in official docs)."""

from __future__ import annotations

from typing import Any

from app.providers._http_llm import HTTPLLMProvider
from app.providers.base import GenerationRequest

BASE_URL = "https://api.anthropic.com/v1"
API_VERSION = "2023-06-01"


class AnthropicProvider(HTTPLLMProvider):
    name = "anthropic"

    def build(self, request: GenerationRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        body = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "temperature": request.temperature,
            "messages": [{"role": "user", "content": request.prompt}],
        }
        return f"{BASE_URL}/messages", headers, body

    def parse(self, data: dict[str, Any]) -> tuple[str, int, int, str | None]:
        text = "".join(
            block.get("text", "") for block in data["content"] if block.get("type") == "text"
        )
        usage = data.get("usage", {})
        in_tok = (
            int(usage.get("input_tokens", 0))
            + int(usage.get("cache_creation_input_tokens", 0) or 0)
            + int(usage.get("cache_read_input_tokens", 0) or 0)
        )
        return text, in_tok, int(usage.get("output_tokens", 0)), data.get("id")
