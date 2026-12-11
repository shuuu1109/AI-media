from __future__ import annotations

import threading
from decimal import Decimal

import pytest

from app.database import session_scope
from app.models import BudgetEntry, ReservationStatus
from app.services import runtime_flags
from app.services.budget_manager import (
    BudgetExceededError,
    BudgetLimits,
    BudgetManager,
    BudgetService,
    BudgetUsage,
    PaidAPIUnavailableError,
    TokenPricing,
    UnknownPricingError,
    compute_usage,
    estimate_token_cost,
    round_up_yen,
)
from tests.conftest import set_production_mode

PRICING = TokenPricing(Decimal("1"), Decimal("4"), Decimal("150"))


def test_estimate_token_cost_rounds_up():
    cost = estimate_token_cost(1_000_000, 500_000, PRICING)
    assert cost == Decimal("450.00")  # (1 + 2) USD * 150
    assert estimate_token_cost(1, 0, PRICING) == Decimal("0.01")  # never rounds down to zero
    assert round_up_yen(Decimal("1.001")) == Decimal("1.01")


@pytest.mark.parametrize("args", [(-1, 0), (0, -1)])
def test_estimate_token_cost_rejects_negative(args):
    with pytest.raises(ValueError):
        estimate_token_cost(*args, PRICING)


def test_invalid_pricing_rejected():
    with pytest.raises(ValueError):
        estimate_token_cost(1, 1, TokenPricing(Decimal("1"), Decimal("1"), Decimal("0")))


def test_validate_request_rules():
    limits = BudgetLimits()
    mgr = BudgetManager(limits, paid_api_enabled=True)
    assert mgr.validate_request(Decimal("100"), BudgetUsage()) == Decimal("120.00")
    with pytest.raises(UnknownPricingError):
        mgr.validate_request(None, BudgetUsage())
    with pytest.raises(BudgetExceededError, match="Project"):
        mgr.validate_request(Decimal("600"), BudgetUsage())  # 720 > 650
    with pytest.raises(BudgetExceededError, match="Monthly"):
        mgr.validate_request(Decimal("10"), BudgetUsage(monthly_spent=Decimal("7995")))
    with pytest.raises(BudgetExceededError, match="Daily"):
        mgr.validate_request(Decimal("10"), BudgetUsage(daily_reserved=Decimal("1495")))
    with pytest.raises(PaidAPIUnavailableError):
        BudgetManager(limits, paid_api_enabled=False).validate_request(Decimal("1"), BudgetUsage())
    with pytest.raises(PaidAPIUnavailableError, match="Emergency"):
        BudgetManager(limits, True, emergency_stop=True).validate_request(
            Decimal("0"), BudgetUsage()
        )
    # zero-cost is allowed even when paid APIs are off
    assert BudgetManager(limits).validate_request(Decimal("0"), BudgetUsage()) == Decimal("0.00")


def test_infrastructure_reserve_is_excluded_from_variable_budget():
    mgr = BudgetManager(
        BudgetLimits(project_limit=Decimal("100000"), daily_limit=Decimal("100000")),
        paid_api_enabled=True,
    )
    # 10,000 - 2,000 reserve = 8,000 available; 7,000 * 1.2 = 8,400 > 8,000
    with pytest.raises(BudgetExceededError, match="Monthly"):
        mgr.validate_request(Decimal("7000"), BudgetUsage())


def test_category_limit():
    mgr = BudgetManager(BudgetLimits(), True, category_limit=Decimal("100"))
    with pytest.raises(BudgetExceededError, match="Category"):
        mgr.validate_request(Decimal("50"), BudgetUsage(category_spent=Decimal("45")))


@pytest.fixture
def paid(monkeypatch, settings):
    settings.paid_api_enabled = True
    set_production_mode("LOW_COST_AUTO")  # paid APIs are never used in FREE_ASSISTED
    yield settings


def test_service_reserve_settle_release_and_reconcile(paid):
    svc = BudgetService(paid)
    r1 = svc.reserve(
        project_id=1,
        category="text_ai",
        provider="x",
        model="m",
        task="t",
        estimated_cost=Decimal("10"),
    )
    assert r1.reserved_jpy == Decimal("12.00")
    with session_scope() as s:
        u = compute_usage(s, 1, "text_ai")
        assert u.project_reserved == Decimal("12.00") and u.monthly_reserved == Decimal("12.00")
    svc.settle(r1, Decimal("8.5"), input_tokens=10, output_tokens=5, request_id="req")
    r2 = svc.reserve(
        project_id=1,
        category="text_ai",
        provider="x",
        model="m",
        task="t",
        estimated_cost=Decimal("5"),
    )
    svc.release(r2, "rejected by provider")
    r3 = svc.reserve(
        project_id=1,
        category="text_ai",
        provider="x",
        model="m",
        task="t",
        estimated_cost=Decimal("5"),
    )
    svc.mark_reconciliation_required(r3, "timeout")
    with session_scope() as s:
        u = compute_usage(s, 1, "text_ai")
        assert u.project_spent == Decimal("8.50")
        assert u.project_reserved == Decimal("6.00")  # reconciliation keeps counting
        summary = svc.summary(s)
        assert summary["reconciliation_required"] == 1
    svc.resolve_reconciliation(r3.entry_id, Decimal("4"), "admin")
    with session_scope() as s:
        entry = s.get(BudgetEntry, r3.entry_id)
        assert entry.status == ReservationStatus.SETTLED and entry.actual_jpy == Decimal("4.00")


def test_free_operation_needs_no_ledger_entry(settings):
    r = BudgetService(settings).reserve(
        project_id=1,
        category="text_ai",
        provider="mock",
        model="mock",
        task="t",
        estimated_cost=Decimal("0"),
    )
    assert r.entry_id is None


def test_paid_api_disabled_in_db_overrides_env(paid):
    with session_scope() as s:
        runtime_flags.set_flag(s, runtime_flags.PAID_API_ENABLED, False, "test")
    with pytest.raises(PaidAPIUnavailableError):
        BudgetService(paid).reserve(
            project_id=1,
            category="text_ai",
            provider="x",
            model="m",
            task="t",
            estimated_cost=Decimal("1"),
        )


def test_emergency_stop_blocks_even_free(settings):
    with session_scope() as s:
        runtime_flags.set_flag(s, runtime_flags.EMERGENCY_STOP, True, "test")
    with pytest.raises(PaidAPIUnavailableError):
        BudgetService(settings).reserve(
            project_id=1,
            category="text_ai",
            provider="mock",
            model="m",
            task="t",
            estimated_cost=Decimal("0"),
        )


def test_concurrent_reservations_never_exceed_project_limit(paid):
    svc = BudgetService(paid)
    ok, refused = [], []

    def worker():
        try:
            svc.reserve(
                project_id=7,
                category="other",
                provider="x",
                model="m",
                task="t",
                estimated_cost=Decimal("40"),
            )  # 48 reserved each; 650 / 48 = 13
            ok.append(1)
        except BudgetExceededError:
            refused.append(1)

    paid.budgets_yaml["category_limits"]["other"] = 100000
    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 13 and len(refused) == 7
    with session_scope() as s:
        assert compute_usage(s, 7).project_reserved <= Decimal("650")
