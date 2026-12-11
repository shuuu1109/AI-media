"""Operator-controlled runtime switches layered on top of environment config.

Safety rules:
* emergency_stop is active if EITHER the environment OR the dashboard says so.
* paid_api_enabled requires BOTH the environment AND the dashboard to allow it,
  so the dashboard can only make the system more conservative than .env.
* auto_publish additionally requires REQUIRE_HUMAN_APPROVAL=false in .env, which
  the initial release keeps locked.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import SystemSetting

EMERGENCY_STOP = "emergency_stop"
PAID_API_ENABLED = "paid_api_enabled"
AUTO_PUBLISH_ENABLED = "auto_publish_enabled"
AUTO_PRODUCTION_ENABLED = "auto_production_enabled"
EMERGENCY_REASON = "emergency_stop_reason"


def _get(session: Session, key: str) -> str | None:
    row = session.get(SystemSetting, key)
    return row.value if row else None


def set_flag(session: Session, key: str, value: bool, actor: str) -> None:
    row = session.get(SystemSetting, key)
    if row is None:
        row = SystemSetting(key=key, value="true" if value else "false", updated_by=actor)
        session.add(row)
    else:
        row.value = "true" if value else "false"
        row.updated_by = actor


def emergency_stop_active(session: Session) -> bool:
    return get_settings().emergency_stop or _get(session, EMERGENCY_STOP) == "true"


def paid_api_enabled(session: Session) -> bool:
    """Paid APIs need .env AND dashboard AND a production mode that allows them."""
    from app.services import production_mode

    if not get_settings().paid_api_enabled:
        return False
    if not production_mode.rule(session, "paid_api"):
        return False
    return _get(session, PAID_API_ENABLED) != "false"


def emergency_reason(session: Session) -> str:
    return _get(session, EMERGENCY_REASON) or ""


def set_text(session: Session, key: str, value: str, actor: str) -> None:
    row = session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value=value, updated_by=actor))
    else:
        row.value = value
        row.updated_by = actor


def get_text(session: Session, key: str, default: str = "") -> str:
    value = _get(session, key)
    return default if value is None else value


def auto_publish_enabled(session: Session) -> bool:
    s = get_settings()
    if not s.auto_publish_enabled or s.require_human_approval:
        return False
    return _get(session, AUTO_PUBLISH_ENABLED) == "true"


def auto_production_enabled(session: Session) -> bool:
    """Automatic project creation by the scheduler. Off until the operator enables it
    (dashboard) AND the production mode allows it (FULL_AUTO)."""
    from app.services import production_mode

    if emergency_stop_active(session):
        return False
    if not production_mode.rule(session, "auto_production"):
        return False
    return _get(session, AUTO_PRODUCTION_ENABLED) == "true"


def snapshot(session: Session) -> dict[str, bool | str]:
    from app.services import production_mode

    s = get_settings()
    return {
        "production_mode": production_mode.get_mode(session),
        "auto_production_enabled": auto_production_enabled(session),
        "mock_mode": s.mock_mode,
        "emergency_stop": emergency_stop_active(session),
        "paid_api_enabled": paid_api_enabled(session),
        "paid_api_env": s.paid_api_enabled,
        "auto_publish_enabled": auto_publish_enabled(session),
        "require_human_approval": s.require_human_approval,
    }
