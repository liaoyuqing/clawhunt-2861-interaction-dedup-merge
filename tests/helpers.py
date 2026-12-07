"""Shared builders for the DB-backed tests."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

BASE = datetime(2026, 5, 6, 10, 0, tzinfo=timezone.utc)


def payload(
    *,
    company_id: str,
    minutes: int = 0,
    summary: str = "活动签到：参会人已到场",
    type: str = "event_checkin",
    contact_id: str | None = None,
    **extra,
) -> dict:
    body = {
        "company_id": company_id,
        "contact_id": contact_id,
        "type": type,
        "occurred_at": (BASE + timedelta(minutes=minutes)).isoformat(),
        "summary": summary,
    }
    body.update(extra)
    return body


def new_uuid() -> str:
    return str(uuid.uuid4())
