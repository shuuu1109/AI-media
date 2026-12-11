"""Verified price lookup. Unknown or unverified prices return None (=> deny)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from app.config import Settings, get_settings
from app.services.budget_manager import TokenPricing


def token_pricing(
    provider: str, model: str, settings: Settings | None = None
) -> TokenPricing | None:
    s = settings or get_settings()
    pricing = s.pricing_yaml or {}
    models = pricing.get("models") or {}
    entry = models.get(f"{provider}:{model}")
    if not isinstance(entry, dict):
        return None
    policy = pricing.get("policy") or {}
    if policy.get("require_verified_at", True) and not entry.get("verified_at"):
        return None
    try:
        inp = Decimal(str(entry["input_per_million_usd"]))
        out = Decimal(str(entry["output_per_million_usd"]))
    except (KeyError, InvalidOperation):
        return None
    if inp < 0 or out < 0:
        return None
    return TokenPricing(
        input_per_million_usd=inp, output_per_million_usd=out, usd_jpy_rate=s.usd_jpy_rate
    )


def unit_price_jpy(key: str, settings: Settings | None = None) -> Decimal | None:
    """Price per unit (e.g. one generated image) for non-token APIs."""
    s = settings or get_settings()
    units = (s.pricing_yaml or {}).get("unit_prices") or {}
    entry = units.get(key)
    if not isinstance(entry, dict) or not entry.get("verified_at"):
        return None
    try:
        return Decimal(str(entry["usd"])) * s.usd_jpy_rate
    except (KeyError, InvalidOperation):
        return None
