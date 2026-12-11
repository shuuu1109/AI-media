from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.database import session_scope
from app.models import BudgetEntry, Job, JobStatus, Project, ProjectStatus, ReservationStatus, Topic
from app.providers.base import ProviderError
from app.providers.gemini import GeminiProvider
from app.services import job_manager
from app.services.ai_gateway import AIGateway, AIUnavailableError, ProjectLimitExceededError
from app.services.budget_manager import UnknownPricingError
from app.services.pipeline import MonthlyProjectLimitError, create_project, run_until_idle
from tests.conftest import make_project, requires_ffmpeg, set_production_mode


@requires_ffmpeg
def test_full_mock_pipeline_runs_end_to_end_but_is_never_publishable():
    with session_scope() as s:
        job_manager.enqueue(s, "discover", channel_id="archaeology", payload={"limit": 3})
    assert run_until_idle("test") == 1
    with session_scope() as s:
        topics = s.execute(select(Topic).where(Topic.channel_id == "archaeology")).scalars().all()
        assert len(topics) == 3 and all(t.contains_mock for t in topics)
        assert all(0 < t.score_total <= 100 for t in topics)
        project = create_project(s, topics[0])
        pid = project.id
    processed = run_until_idle("test", max_jobs=50)
    assert processed >= 10
    with session_scope() as s:
        jobs = s.execute(select(Job).where(Job.project_id == pid)).scalars().all()
        failed = [(j.job_type, j.error) for j in jobs if j.status != JobStatus.SUCCEEDED]
        assert not failed, failed
        p = s.get(Project, pid)
        assert p.contains_mock
        assert p.status == ProjectStatus.ON_HOLD  # quality gate rejects mock data
        assert p.llm_calls <= 10
        assert p.unique_angle and p.viewer_takeaway and p.differentiation
        kinds = {(o.kind, o.language) for o in p.outputs}
        for lang in ("ja", "en"):
            for kind in ("video", "thumbnail", "subtitle", "audio"):
                assert (kind, lang) in kinds
            assert Path(
                next(o.path for o in p.outputs if o.kind == "video" and o.language == lang)
            ).exists()
        checks = {c["id"]: c["status"] for c in p.quality_report["checks"]}
        assert checks["mock"] == "fail" and checks["video_ja"] in {"pass", "warn", "fail"}
        assert checks["licenses"] == "pass"
        assert {c.classification for c in p.claims} <= {
            "verified_fact",
            "supported_theory",
            "disputed_hypothesis",
            "myth_or_tradition",
        }
        # no paid spend in mock mode
        assert s.execute(select(BudgetEntry)).first() is None


def test_monthly_project_limit(settings):
    settings.max_monthly_projects = 1
    with session_scope() as s:
        t1 = Topic(channel_id="archaeology", title="A", fingerprint="a")
        t2 = Topic(channel_id="archaeology", title="B", fingerprint="b")
        s.add_all([t1, t2])
        s.flush()
        create_project(s, t1, start=False)
        with pytest.raises(MonthlyProjectLimitError):
            create_project(s, t2, start=False)


def test_disabled_channel_cannot_start_project():
    with session_scope() as s:
        t = Topic(channel_id="corporate", title="Nokia", fingerprint="n")
        s.add(t)
        s.flush()
        with pytest.raises(PermissionError):
            create_project(s, t, start=False)


# ---------------------------------------------------------------------------
# Paid provider path (non-mock) with an HTTP mock transport
# ---------------------------------------------------------------------------


@pytest.fixture
def paid_gemini(settings):
    settings.mock_mode = False
    settings.paid_api_enabled = True
    set_production_mode("LOW_COST_AUTO")  # paid APIs are never used in FREE_ASSISTED
    settings.models_yaml["providers"]["gemini"] = {"enabled": True, "model": None}
    settings.models_yaml["tiers"] = {"economy": "gemini", "quality": "gemini"}
    settings.gemini_model = "test-model"
    settings.gemini_api_key = "test-key"
    settings.pricing_yaml["models"] = {
        "gemini:test-model": {
            "input_per_million_usd": "1",
            "output_per_million_usd": "2",
            "verified_at": "2026-12-01",
        }
    }
    return settings


def _gemini(settings, handler):
    return GeminiProvider("test-key", settings, transport=httpx.MockTransport(handler))


def test_paid_call_reserves_and_settles(paid_gemini):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["x-goog-api-key"] == "test-key"
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps({"title": "ok"})}]}}],
                "usageMetadata": {
                    "promptTokenCount": 1000,
                    "candidatesTokenCount": 200,
                    "thoughtsTokenCount": 50,
                },
                "responseId": "r1",
            },
        )

    with session_scope() as s:
        pid = make_project(s).id
    gw = AIGateway(paid_gemini, providers={"gemini": _gemini(paid_gemini, handler)})
    res = gw.generate_sync(task="metadata", prompt_name="metadata", data={"x": 1}, project_id=pid)
    assert res.data == {"title": "ok"} and not res.mock and len(calls) == 1
    with session_scope() as s:
        entry = s.execute(select(BudgetEntry)).scalar_one()
        assert entry.status == ReservationStatus.SETTLED
        # (1000*1 + 250*2)/1e6 USD * 150 = 0.225 -> 0.23 JPY
        assert entry.actual_jpy == Decimal("0.23")
        p = s.get(Project, pid)
        assert p.llm_calls == 1 and p.input_tokens == 1000 and p.output_tokens == 250
    # identical request: served from cache, no second HTTP call
    gw.generate_sync(task="metadata", prompt_name="metadata", data={"x": 1}, project_id=pid)
    assert len(calls) == 1


def test_timeout_marks_reconciliation_required(paid_gemini):
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    gw = AIGateway(paid_gemini, providers={"gemini": _gemini(paid_gemini, handler)})
    with pytest.raises(ProviderError):
        gw.generate_sync(task="metadata", prompt_name="metadata", data={"x": 2})
    with session_scope() as s:
        entry = s.execute(select(BudgetEntry)).scalar_one()
        assert entry.status == ReservationStatus.RECONCILIATION_REQUIRED


def test_client_error_releases_reservation(paid_gemini):
    gw = AIGateway(
        paid_gemini,
        providers={
            "gemini": _gemini(paid_gemini, lambda r: httpx.Response(400, json={"error": "bad"}))
        },
    )
    with pytest.raises(ProviderError):
        gw.generate_sync(task="metadata", prompt_name="metadata", data={"x": 3})
    with session_scope() as s:
        assert s.execute(select(BudgetEntry)).scalar_one().status == ReservationStatus.RELEASED


def test_unverified_price_denies_before_any_http_call(paid_gemini):
    paid_gemini.pricing_yaml["models"]["gemini:test-model"]["verified_at"] = None
    called = []
    gw = AIGateway(
        paid_gemini,
        providers={
            "gemini": _gemini(paid_gemini, lambda r: called.append(r) or httpx.Response(200))
        },
    )
    with pytest.raises(UnknownPricingError):
        gw.generate_sync(task="metadata", prompt_name="metadata", data={"x": 4})
    assert called == []


def test_project_call_limit(paid_gemini):
    paid_gemini.max_project_llm_calls = 1

    def handler(request):
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "{}"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 1},
            },
        )

    with session_scope() as s:
        pid = make_project(s).id
    gw = AIGateway(paid_gemini, providers={"gemini": _gemini(paid_gemini, handler)})
    gw.generate_sync(task="metadata", prompt_name="metadata", data={"a": 1}, project_id=pid)
    with pytest.raises(ProjectLimitExceededError):
        gw.generate_sync(task="metadata", prompt_name="metadata", data={"a": 2}, project_id=pid)


def test_no_provider_configured_outside_mock_mode(settings):
    settings.mock_mode = False
    with pytest.raises(AIUnavailableError):
        AIGateway(settings).resolve("script_generation")
