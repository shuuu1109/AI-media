"""Operator notifications: stored in DB (shown on dashboard) + optional webhook."""

from __future__ import annotations

import logging

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Notification

log = logging.getLogger(__name__)


def notify(
    session: Session,
    title: str,
    message: str = "",
    level: str = "info",
    transport: httpx.BaseTransport | None = None,
) -> Notification:
    note = Notification(level=level, title=title[:200], message=message[:4000])
    session.add(note)
    url = get_settings().notification_webhook_url
    if url:
        try:
            with httpx.Client(timeout=10, transport=transport) as client:
                resp = client.post(
                    url,
                    json={
                        "text": f"[{level.upper()}] {title}\n{message}"[:1900],
                        "content": f"[{level.upper()}] {title}\n{message}"[:1900],
                    },
                )
            note.delivered = resp.status_code < 400
        except httpx.HTTPError as exc:  # notification must never break the pipeline
            log.warning("webhook notification failed: %s", exc)
    session.flush()
    return note
