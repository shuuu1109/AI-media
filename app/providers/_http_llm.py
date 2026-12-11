"""Shared logic for HTTP based LLM providers (Gemini / OpenAI / Anthropic)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.providers.base import (
    AIProvider,
    GenerationRequest,
    GenerationResponse,
    ProviderError,
    ProviderNotConfiguredError,
    estimate_tokens,
)
from app.providers.pricing import token_pricing
from app.services.budget_manager import estimate_token_cost


class HTTPLLMProvider(AIProvider):
    name = "http"
    timeout_seconds = 120.0

    def __init__(
        self,
        api_key: str,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ProviderNotConfiguredError(f"{self.name}: API key is not set")
        self.api_key = api_key
        self.settings = settings or get_settings()
        self.transport = transport

    # -- cost ----------------------------------------------------------------
    def estimate_cost(self, request: GenerationRequest) -> Decimal | None:
        if not request.model:
            return None
        pricing = token_pricing(self.name, request.model, self.settings)
        if pricing is None:
            return None
        # Worst case: full estimated input + the whole output allowance
        # (reasoning/thinking tokens are billed as output and capped by it).
        input_tokens = min(estimate_tokens(request.prompt), request.max_input_tokens)
        return estimate_token_cost(input_tokens, request.max_output_tokens, pricing)

    def actual_cost(self, model: str, input_tokens: int, output_tokens: int) -> Decimal | None:
        pricing = token_pricing(self.name, model, self.settings)
        if pricing is None:
            return None
        return estimate_token_cost(input_tokens, output_tokens, pricing)

    # -- transport -------------------------------------------------------------
    def build(self, request: GenerationRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        raise NotImplementedError

    def parse(self, data: dict[str, Any]) -> tuple[str, int, int, str | None]:
        raise NotImplementedError

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        if not request.model:
            raise ProviderNotConfiguredError(f"{self.name}: model is not configured")
        if estimate_tokens(request.prompt) > request.max_input_tokens:
            raise ProviderError("input exceeds max_input_tokens; compress before sending")
        url, headers, body = self.build(request)
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, transport=self.transport
            ) as client:
                resp = await client.post(url, headers=headers, json=body)
        except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError) as exc:
            raise ProviderError(f"{self.name}: {exc!r}", billing_unknown=True) from exc
        except httpx.HTTPError as exc:
            # Connection could not be established: nothing was processed.
            raise ProviderError(f"{self.name}: {exc!r}", billing_unknown=False) from exc
        if resp.status_code >= 500:
            raise ProviderError(f"{self.name}: HTTP {resp.status_code}", billing_unknown=True)
        if resp.status_code >= 400:
            raise ProviderError(
                f"{self.name}: HTTP {resp.status_code}: {resp.text[:300]}",
                billing_unknown=False,
            )
        try:
            data = resp.json()
            text, in_tok, out_tok, req_id = self.parse(data)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            # The provider answered 2xx, so it most likely billed the request.
            raise ProviderError(
                f"{self.name}: unexpected response format", billing_unknown=True
            ) from exc
        return GenerationResponse(
            text=text,
            provider=self.name,
            model=request.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_jpy=self.actual_cost(request.model, in_tok, out_tok),
            request_id=req_id,
            metadata={"publishable": True},
        )
