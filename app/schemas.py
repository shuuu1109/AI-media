"""Pydantic schemas for API responses and validated inputs."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, HttpUrl


class BudgetSummary(BaseModel):
    month: str
    monthly_limit: Decimal
    infrastructure_reserve: Decimal
    variable_limit: Decimal
    monthly_spent: Decimal
    monthly_reserved: Decimal
    monthly_remaining: Decimal
    daily_limit: Decimal
    daily_spent: Decimal
    daily_reserved: Decimal
    project_limit: Decimal
    reconciliation_required: int


class StatusResponse(BaseModel):
    app: str
    flags: dict[str, bool | str]
    budget: BudgetSummary
    jobs: dict[str, int]
    projects: dict[str, int]
    cache: dict[str, Any]


class ManualTopic(BaseModel):
    channel_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=3, max_length=300)
    summary: str = Field(default="", max_length=4000)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    source_url: HttpUrl | None = None


class ManualSource(BaseModel):
    title: str = Field(min_length=3, max_length=500)
    url: HttpUrl | None = None
    text: str = Field(min_length=20, max_length=50_000)
    publisher: str | None = Field(default=None, max_length=300)
    published: str | None = Field(default=None, max_length=40)


class ApprovalInput(BaseModel):
    comment: str = Field(default="", max_length=2000)
    publish_at: datetime | None = None
    ai_disclosure_confirmed: bool = False


class ProjectOut(BaseModel):
    id: int
    channel_id: str
    title: str
    status: str
    status_label: str
    contains_mock: bool
    llm_calls: int
    created_at: datetime

    model_config = {"from_attributes": True}
