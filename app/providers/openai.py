"""OpenAI Responses API. Model id from OPENAI_MODEL (verify in official docs)."""

from __future__ import annotations

from typing import Any

from app.providers._http_llm import HTTPLLMProvider
from app.providers.base import GenerationRequest

BASE_URL = "https://api.openai.com/v1"


class OpenAIProvider(HTTPLLMProvider):
    name = "openai"

    def build(self, request: GenerationRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        headers = {"authorization": f"Bearer {self.api_key}", "content-type": "application/json"}
        body = {
            "model": request.model,
            "input": request.prompt,
            "max_output_tokens": request.max_output_tokens,
            "store": False,
        }
        return f"{BASE_URL}/responses", headers, body

    def parse(self, data: dict[str, Any]) -> tuple[str, int, int, str | None]:
        text = data.get("output_text")
        if not text:
            chunks: list[str] = []
            for item in data.get("output", []):
                for content in item.get("content", []) or []:
                    if content.get("type") in {"output_text", "text"}:
                        chunks.append(content.get("text", ""))
            text = "".join(chunks)
        if not text:
            raise KeyError("no text output")
        usage = data.get("usage", {})
        # output_tokens already includes reasoning tokens
        return (
            text,
            int(usage.get("input_tokens", 0)),
            int(usage.get("output_tokens", 0)),
            data.get("id"),
        )
