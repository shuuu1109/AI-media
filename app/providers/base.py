"""Common provider interfaces."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class GenerationRequest:
    task: str
    prompt: str
    model: str
    max_input_tokens: int
    max_output_tokens: int
    temperature: float = 0.3
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GenerationResponse:
    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_jpy: Decimal | None
    request_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class ProviderError(RuntimeError):
    """Raised by providers.

    ``billing_unknown`` is True when the request may have reached the provider
    and been billed (timeouts, dropped connections, 5xx after processing).
    """

    def __init__(self, message: str, *, billing_unknown: bool = False) -> None:
        super().__init__(message)
        self.billing_unknown = billing_unknown


class ProviderNotConfiguredError(RuntimeError):
    pass


class AIProvider(ABC):
    name: str = "base"

    @abstractmethod
    def estimate_cost(self, request: GenerationRequest) -> Decimal | None:
        raise NotImplementedError

    @abstractmethod
    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        raise NotImplementedError


def estimate_tokens(text: str) -> int:
    """Conservative token estimate without calling a tokenizer API.

    Uses UTF-8 bytes / 2: over-estimates English (~4 chars/token) and Japanese
    (~1 token/char, 3 bytes/char) so budget checks err on the safe side.
    """
    return max(1, math.ceil(len(text.encode("utf-8")) / 2))
