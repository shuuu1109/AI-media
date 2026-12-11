"""Google Gemini API (generateContent REST endpoint).

Model id comes from GEMINI_MODEL / config/models.yaml - confirm it against the
official documentation; nothing is hard-coded here.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from app.providers._http_llm import HTTPLLMProvider
from app.providers.base import GenerationRequest

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider(HTTPLLMProvider):
    name = "gemini"

    def build(self, request: GenerationRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        url = f"{BASE_URL}/models/{quote(request.model, safe='')}:generateContent"
        headers = {"x-goog-api-key": self.api_key, "content-type": "application/json"}
        body = {
            "contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
            "generationConfig": {
                "temperature": request.temperature,
                "maxOutputTokens": request.max_output_tokens,
                "responseMimeType": "application/json",
            },
        }
        return url, headers, body

    def parse(self, data: dict[str, Any]) -> tuple[str, int, int, str | None]:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts)
        usage = data.get("usageMetadata", {})
        in_tok = int(usage.get("promptTokenCount", 0))
        # thinking tokens are billed as output
        out_tok = int(usage.get("candidatesTokenCount", 0)) + int(
            usage.get("thoughtsTokenCount", 0)
        )
        return text, in_tok, out_tok, data.get("responseId")
