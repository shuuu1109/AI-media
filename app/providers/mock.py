"""Deterministic offline provider. Its output must never be published."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from app.providers.base import AIProvider, GenerationRequest, GenerationResponse


class MockProvider(AIProvider):
    name = "mock"

    def estimate_cost(self, request: GenerationRequest) -> Decimal:
        return Decimal("0")

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        digest = hashlib.sha256(request.prompt.encode("utf-8")).hexdigest()
        result = {
            "mock": True,
            "task": request.task,
            "message": "This is demonstration data and must not be publicly published.",
            "content_hash": digest,
        }
        return GenerationResponse(
            text=json.dumps(result, ensure_ascii=False),
            provider="mock",
            model="mock-v1",
            input_tokens=0,
            output_tokens=0,
            cost_jpy=Decimal("0"),
            request_id=digest,
            metadata={"publishable": False},
        )
