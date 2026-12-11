"""Budget control for every paid operation.

The pure ``BudgetManager`` validates a single request against limits. The
``BudgetService`` wraps it with a persistent ledger (``budget_entries``) and
SQLite ``BEGIN IMMEDIATE`` transactions so that two workers can never both
reserve the last yen:

1. BEGIN IMMEDIATE (take write lock)
2. read the latest spent + reserved amounts
3. validate and insert a ``reserved`` entry
4. COMMIT
5. caller performs the API request
6. ``settle()`` records actual cost and releases the reservation, or
   ``release()`` when the provider definitely did not charge, or
   ``mark_reconciliation_required()`` when the outcome is unknown (timeout):
   the reserved amount keeps counting against the budget until an operator
   resolves it.

Local accounting cannot guarantee the provider's invoice; also configure the
provider-side spending caps where available (see docs/COST_MANAGEMENT.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import immediate_session
from app.models import BudgetEntry, ReservationStatus
from app.services import runtime_flags


class BudgetExceededError(RuntimeError):
    pass


class UnknownPricingError(RuntimeError):
    pass


class PaidAPIUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class BudgetLimits:
    monthly_limit: Decimal = Decimal("10000")
    infrastructure_reserve: Decimal = Decimal("2000")
    daily_limit: Decimal = Decimal("1500")
    project_limit: Decimal = Decimal("650")
    safety_multiplier: Decimal = Decimal("1.20")


@dataclass(frozen=True)
class BudgetUsage:
    monthly_spent: Decimal = Decimal("0")
    monthly_reserved: Decimal = Decimal("0")
    daily_spent: Decimal = Decimal("0")
    daily_reserved: Decimal = Decimal("0")
    project_spent: Decimal = Decimal("0")
    project_reserved: Decimal = Decimal("0")
    category_spent: Decimal = Decimal("0")
    category_reserved: Decimal = Decimal("0")


@dataclass(frozen=True)
class TokenPricing:
    input_per_million_usd: Decimal
    output_per_million_usd: Decimal
    usd_jpy_rate: Decimal


def round_up_yen(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_UP)


def estimate_token_cost(
    input_tokens: int,
    output_tokens: int,
    pricing: TokenPricing,
    additional_cost_usd: Decimal = Decimal("0"),
) -> Decimal:
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("Token counts must be non-negative")
    if additional_cost_usd < 0:
        raise ValueError("Additional costs must be non-negative")
    if (
        pricing.input_per_million_usd < 0
        or pricing.output_per_million_usd < 0
        or pricing.usd_jpy_rate <= 0
    ):
        raise ValueError("Invalid pricing configuration")
    million = Decimal("1000000")
    input_cost = Decimal(input_tokens) / million * pricing.input_per_million_usd
    output_cost = Decimal(output_tokens) / million * pricing.output_per_million_usd
    return round_up_yen((input_cost + output_cost + additional_cost_usd) * pricing.usd_jpy_rate)


class BudgetManager:
    def __init__(
        self,
        limits: BudgetLimits,
        paid_api_enabled: bool = False,
        emergency_stop: bool = False,
        category_limit: Decimal | None = None,
    ) -> None:
        self.limits = limits
        self.paid_api_enabled = paid_api_enabled
        self.emergency_stop = emergency_stop
        self.category_limit = category_limit

    def validate_request(
        self,
        estimated_cost: Decimal | None,
        usage: BudgetUsage,
    ) -> Decimal:
        if self.emergency_stop:
            raise PaidAPIUnavailableError("Emergency stop is active")
        if estimated_cost is None:
            raise UnknownPricingError("Verified API pricing is required")
        if estimated_cost < 0:
            raise ValueError("Estimated cost must be non-negative")
        if estimated_cost > 0 and not self.paid_api_enabled:
            raise PaidAPIUnavailableError("Paid API usage is disabled")

        reserved_cost = round_up_yen(estimated_cost * self.limits.safety_multiplier)
        monthly_available = (
            self.limits.monthly_limit
            - self.limits.infrastructure_reserve
            - usage.monthly_spent
            - usage.monthly_reserved
        )
        daily_available = self.limits.daily_limit - usage.daily_spent - usage.daily_reserved
        project_available = self.limits.project_limit - usage.project_spent - usage.project_reserved
        if reserved_cost > monthly_available:
            raise BudgetExceededError("Monthly budget would be exceeded")
        if reserved_cost > daily_available:
            raise BudgetExceededError("Daily budget would be exceeded")
        if reserved_cost > project_available:
            raise BudgetExceededError("Project budget would be exceeded")
        if self.category_limit is not None:
            category_available = (
                self.category_limit - usage.category_spent - usage.category_reserved
            )
            if reserved_cost > category_available:
                raise BudgetExceededError("Category budget would be exceeded")
        return reserved_cost


# ---------------------------------------------------------------------------
# Persistent ledger
# ---------------------------------------------------------------------------

OPEN_STATUSES = (ReservationStatus.RESERVED, ReservationStatus.RECONCILIATION_REQUIRED)


def time_keys(settings: Settings | None = None, now: datetime | None = None) -> tuple[str, str]:
    s = settings or get_settings()
    tz = ZoneInfo(s.timezone)
    current = now.astimezone(tz) if now else datetime.now(tz)
    return current.strftime("%Y-%m-%d"), current.strftime("%Y-%m")


def limits_from_settings(settings: Settings | None = None) -> BudgetLimits:
    s = settings or get_settings()
    return BudgetLimits(
        monthly_limit=s.monthly_budget_jpy,
        infrastructure_reserve=s.monthly_infrastructure_reserve_jpy,
        daily_limit=s.daily_budget_jpy,
        project_limit=s.project_budget_jpy,
        safety_multiplier=s.cost_safety_multiplier,
    )


def _sum(session: Session, column, *conditions) -> Decimal:  # type: ignore[no-untyped-def]
    value = session.execute(select(func.coalesce(func.sum(column), 0)).where(*conditions)).scalar()
    return Decimal(str(value or 0))


def compute_usage(
    session: Session,
    project_id: int | None,
    category: str | None = None,
    now: datetime | None = None,
) -> BudgetUsage:
    day_key, month_key = time_keys(now=now)
    settled = BudgetEntry.status == ReservationStatus.SETTLED
    open_ = BudgetEntry.status.in_(OPEN_STATUSES)
    month = BudgetEntry.month_key == month_key
    day = BudgetEntry.day_key == day_key
    usage = {
        "monthly_spent": _sum(session, BudgetEntry.actual_jpy, settled, month),
        "monthly_reserved": _sum(session, BudgetEntry.reserved_jpy, open_, month),
        "daily_spent": _sum(session, BudgetEntry.actual_jpy, settled, day),
        "daily_reserved": _sum(session, BudgetEntry.reserved_jpy, open_, day),
    }
    if project_id is not None:
        proj = BudgetEntry.project_id == project_id
        usage["project_spent"] = _sum(session, BudgetEntry.actual_jpy, settled, proj)
        usage["project_reserved"] = _sum(session, BudgetEntry.reserved_jpy, open_, proj)
    if category is not None:
        cat = BudgetEntry.category == category
        usage["category_spent"] = _sum(session, BudgetEntry.actual_jpy, settled, month, cat)
        usage["category_reserved"] = _sum(session, BudgetEntry.reserved_jpy, open_, month, cat)
    return BudgetUsage(**usage)


@dataclass(frozen=True)
class Reservation:
    entry_id: int | None  # None for free (zero-cost) operations
    reserved_jpy: Decimal


class BudgetService:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def category_limit(self, category: str) -> Decimal | None:
        limits = self.settings.budgets_yaml.get("category_limits", {}) or {}
        if category not in limits:
            return None
        return Decimal(str(limits[category]))

    def channel_limit(self, channel_id: str) -> Decimal | None:
        limits = self.settings.budgets_yaml.get("channel_limits", {}) or {}
        if channel_id not in limits:
            return None
        return Decimal(str(limits[channel_id]))

    def channel_usage(self, session: Session, channel_id: str) -> Decimal:
        from app.models import Project

        _, month_key = time_keys(self.settings)
        ids = select(Project.id).where(Project.channel_id == channel_id)
        in_channel = BudgetEntry.project_id.in_(ids)
        month = BudgetEntry.month_key == month_key
        spent = _sum(
            session,
            BudgetEntry.actual_jpy,
            BudgetEntry.status == ReservationStatus.SETTLED,
            month,
            in_channel,
        )
        reserved = _sum(
            session,
            BudgetEntry.reserved_jpy,
            BudgetEntry.status.in_(OPEN_STATUSES),
            month,
            in_channel,
        )
        return spent + reserved  # fmt: skip

    def _check_channel_limit(
        self, session: Session, project_id: int | None, amount: Decimal
    ) -> None:
        if project_id is None:
            return
        from app.models import Project

        project = session.get(Project, project_id)
        if project is None:
            return
        limit = self.channel_limit(project.channel_id)
        if limit is not None and self.channel_usage(session, project.channel_id) + amount > limit:
            raise BudgetExceededError("Channel budget would be exceeded")

    def estimate_preview(
        self,
        session: Session,
        *,
        project_id: int | None,
        category: str,
        estimated_cost: Decimal | None,
    ) -> dict[str, object]:
        """What a paid call would cost and whether it would be allowed — shown to the operator
        BEFORE running it. Never reserves or calls anything."""
        manager = BudgetManager(
            limits_from_settings(self.settings),
            paid_api_enabled=runtime_flags.paid_api_enabled(session),
            emergency_stop=runtime_flags.emergency_stop_active(session),
            category_limit=self.category_limit(category),
        )
        try:
            reserved = manager.validate_request(
                estimated_cost, compute_usage(session, project_id, category)
            )
            self._check_channel_limit(session, project_id, reserved)
            return {"allowed": True, "estimated_jpy": estimated_cost, "reserved_jpy": reserved,
                    "reason": ""}  # fmt: skip
        except (BudgetExceededError, UnknownPricingError, PaidAPIUnavailableError) as exc:
            return {"allowed": False, "estimated_jpy": estimated_cost, "reserved_jpy": None,
                    "reason": str(exc)}  # fmt: skip

    def reserve(
        self,
        *,
        project_id: int | None,
        category: str,
        provider: str,
        model: str,
        task: str,
        estimated_cost: Decimal | None,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> Reservation:
        with immediate_session() as session:
            manager = BudgetManager(
                limits_from_settings(self.settings),
                paid_api_enabled=runtime_flags.paid_api_enabled(session),
                emergency_stop=runtime_flags.emergency_stop_active(session),
                category_limit=self.category_limit(category),
            )
            if estimated_cost is not None and estimated_cost == 0:
                # Free operation: still honour emergency stop, no ledger entry.
                if manager.emergency_stop:
                    raise PaidAPIUnavailableError("Emergency stop is active")
                return Reservation(entry_id=None, reserved_jpy=Decimal("0"))
            usage = compute_usage(session, project_id, category)
            reserved = manager.validate_request(estimated_cost, usage)
            self._check_channel_limit(session, project_id, reserved)
            day_key, month_key = time_keys(self.settings)
            entry = BudgetEntry(
                project_id=project_id,
                category=category,
                provider=provider,
                model=model,
                task=task,
                status=ReservationStatus.RESERVED,
                estimated_jpy=estimated_cost,
                reserved_jpy=reserved,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                day_key=day_key,
                month_key=month_key,
            )
            session.add(entry)
            session.flush()
            return Reservation(entry_id=entry.id, reserved_jpy=reserved)

    def settle(
        self,
        reservation: Reservation,
        actual_cost: Decimal,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        request_id: str | None = None,
    ) -> None:
        if reservation.entry_id is None:
            return
        if actual_cost < 0:
            raise ValueError("actual cost must be non-negative")
        with immediate_session() as session:
            entry = session.get(BudgetEntry, reservation.entry_id)
            if entry is None:
                raise LookupError("reservation not found")
            entry.status = ReservationStatus.SETTLED
            entry.actual_jpy = round_up_yen(actual_cost)
            entry.input_tokens = input_tokens
            entry.output_tokens = output_tokens
            entry.request_id = request_id

    def release(self, reservation: Reservation, note: str = "") -> None:
        """The provider definitely did not charge (e.g. request rejected before processing)."""
        if reservation.entry_id is None:
            return
        with immediate_session() as session:
            entry = session.get(BudgetEntry, reservation.entry_id)
            if entry is None:
                return
            entry.status = ReservationStatus.RELEASED
            entry.actual_jpy = Decimal("0")
            entry.note = note[:2000]

    def mark_reconciliation_required(self, reservation: Reservation, note: str) -> None:
        """Outcome unknown (timeout / connection reset). Keep the reservation counted."""
        if reservation.entry_id is None:
            return
        with immediate_session() as session:
            entry = session.get(BudgetEntry, reservation.entry_id)
            if entry is None:
                return
            entry.status = ReservationStatus.RECONCILIATION_REQUIRED
            entry.note = note[:2000]

    def resolve_reconciliation(self, entry_id: int, actual_cost: Decimal, actor: str) -> None:
        with immediate_session() as session:
            entry = session.get(BudgetEntry, entry_id)
            if entry is None or entry.status != ReservationStatus.RECONCILIATION_REQUIRED:
                raise LookupError("no reconciliation entry")
            entry.status = ReservationStatus.SETTLED
            entry.actual_jpy = round_up_yen(actual_cost)
            entry.note = (entry.note + f"\nresolved by {actor}").strip()

    def summary(self, session: Session) -> dict[str, Decimal | int | str]:
        usage = compute_usage(session, None)
        limits = limits_from_settings(self.settings)
        _, month_key = time_keys(self.settings)
        variable_limit = limits.monthly_limit - limits.infrastructure_reserve
        reconciliation = session.execute(
            select(func.count()).where(
                BudgetEntry.status == ReservationStatus.RECONCILIATION_REQUIRED
            )
        ).scalar_one()
        return {
            "month": month_key,
            "monthly_limit": limits.monthly_limit,
            "infrastructure_reserve": limits.infrastructure_reserve,
            "variable_limit": variable_limit,
            "monthly_spent": usage.monthly_spent,
            "monthly_reserved": usage.monthly_reserved,
            "monthly_remaining": variable_limit - usage.monthly_spent - usage.monthly_reserved,
            "daily_limit": limits.daily_limit,
            "daily_spent": usage.daily_spent,
            "daily_reserved": usage.daily_reserved,
            "project_limit": limits.project_limit,
            "reconciliation_required": int(reconciliation),
        }
