"""Change history for CRM objects.

The shared change-log ticket (S2-CRM-0xx) has not landed yet, so this module
ships a working implementation behind the agreed signature and keeps the
seam in one place: :func:`set_recorder` / :func:`get_recorder`. When the
shared implementation arrives, only ``_DEFAULT`` is replaced.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from crm.models import ChangeLog


def record_change(
    session: Session,
    object_type: str,
    object_id: uuid.UUID,
    action: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    actor: uuid.UUID | None = None,
    reason: str | None = None,
    operation_id: uuid.UUID | None = None,
    org_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Append one row to ``crm_change_log`` and return its id."""
    row = ChangeLog(
        org_id=org_id,
        object_type=object_type,
        object_id=object_id,
        action=action,
        before=before,
        after=after,
        actor_id=actor,
        reason=reason,
        operation_id=operation_id,
    )
    session.add(row)
    session.flush()
    return row.id


Recorder = Callable[..., uuid.UUID]

_DEFAULT: Recorder = record_change
_current: Recorder = _DEFAULT


def get_recorder() -> Recorder:
    return _current


def set_recorder(recorder: Recorder | None) -> None:
    """Swap the implementation (``None`` restores the built-in one)."""
    global _current
    _current = recorder or _DEFAULT


def reset_recorder() -> None:
    set_recorder(None)
