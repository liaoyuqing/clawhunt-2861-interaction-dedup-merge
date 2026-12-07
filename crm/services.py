"""Write paths: creating interactions (with duplicate hints) and merging them."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from crm import changelog
from crm.config import Settings
from crm.dedup import interaction as dedup
from crm.models import Interaction

#: How many merged-in interactions a single merge may take.
MERGE_MAX_DUPLICATES = 10


class ServiceError(Exception):
    """Domain error carrying an HTTP status and a stable code."""

    def __init__(self, status_code: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra

    def payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


@dataclass(frozen=True)
class InteractionInput:
    """Validated payload for one interaction create."""

    company_id: uuid.UUID
    contact_id: uuid.UUID | None
    type: str
    occurred_at: datetime
    summary: str
    duration_minutes: int | None = None
    next_action: str | None = None
    next_action_due: Any = None
    lead_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None
    source: str | None = None
    site_id: uuid.UUID | None = None


def _as_draft(payload: InteractionInput) -> dedup.Draft:
    return dedup.Draft(
        company_id=payload.company_id,
        contact_id=payload.contact_id,
        type=payload.type,
        occurred_at=payload.occurred_at,
        summary=payload.summary,
    )


def create_interaction(
    session: Session,
    payload: InteractionInput,
    *,
    org_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    settings: Settings,
    exclude_ids: Sequence[uuid.UUID] = (),
) -> tuple[Interaction, list[uuid.UUID]]:
    """Insert one interaction and report the ids it may duplicate.

    The write is never blocked: duplicates are reported, not rejected, because
    operators legitimately re-record an interaction and decide later. The
    caller is responsible for committing.
    """
    duplicates = dedup.possible_duplicates(
        session,
        _as_draft(payload),
        settings,
        org_id=org_id,
        exclude_ids=exclude_ids,
    )
    row = Interaction(
        id=uuid.uuid4(),
        org_id=org_id,
        site_id=payload.site_id,
        company_id=payload.company_id,
        contact_id=payload.contact_id,
        type=payload.type,
        occurred_at=payload.occurred_at,
        summary=payload.summary,
        duration_minutes=payload.duration_minutes,
        next_action=payload.next_action,
        next_action_due=payload.next_action_due,
        lead_id=payload.lead_id,
        opportunity_id=payload.opportunity_id,
        source=payload.source,
        created_by=actor_id,
    )
    session.add(row)
    session.flush()
    return row, [candidate.id for candidate in duplicates]


def create_batch(
    session: Session,
    payloads: Sequence[InteractionInput],
    *,
    org_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    settings: Settings,
) -> list[tuple[Interaction, list[uuid.UUID]]]:
    """Insert a batch; each row gets its own duplicate hint.

    Rows inserted earlier in the same batch are visible to later rows (the
    batch is flushed row by row), so an in-batch duplicate is reported on the
    later row exactly like a duplicate against previously stored data. Both
    rows still land.
    """
    results: list[tuple[Interaction, list[uuid.UUID]]] = []
    stored: list[uuid.UUID] = []
    for payload in payloads:
        row, hints = create_interaction(
            session,
            payload,
            org_id=org_id,
            actor_id=actor_id,
            settings=settings,
            exclude_ids=(),
        )
        stored.append(row.id)
        results.append((row, hints))
    return results


@dataclass(frozen=True)
class MergePlan:
    """What a merge is going to do, computed before anything is written."""

    master: Interaction
    duplicates: list[Interaction]
    summary: str
    appended_ids: list[uuid.UUID]
    duration_minutes: int | None
    next_action: str | None
    next_action_due: Any
    lead_id: uuid.UUID | None
    opportunity_id: uuid.UUID | None


def _first_non_empty(*values: Any) -> Any:
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and value == "":
            continue
        return value
    return None


def plan_merge(
    session: Session,
    *,
    org_id: uuid.UUID,
    master_id: uuid.UUID,
    duplicate_ids: Sequence[uuid.UUID],
    settings: Settings,
) -> MergePlan:
    """Validate a merge and compute the resulting field values."""
    if not duplicate_ids:
        raise ServiceError(422, "DUPLICATES_REQUIRED", "duplicate_ids must contain 1 to 10 ids")
    if len(duplicate_ids) > MERGE_MAX_DUPLICATES:
        raise ServiceError(
            422,
            "DUPLICATES_TOO_MANY",
            f"duplicate_ids accepts at most {MERGE_MAX_DUPLICATES} ids",
            limit=MERGE_MAX_DUPLICATES,
            received=len(duplicate_ids),
        )
    if len(set(duplicate_ids)) != len(duplicate_ids):
        raise ServiceError(422, "DUPLICATES_NOT_UNIQUE", "duplicate_ids contains repeated ids")
    if master_id in set(duplicate_ids):
        raise ServiceError(422, "MASTER_IN_DUPLICATES", "master_id must not appear in duplicate_ids")

    master = session.get(Interaction, master_id)
    if master is None or master.org_id != org_id or master.deleted_at is not None:
        raise ServiceError(404, "MASTER_NOT_FOUND", "master interaction not found")

    rows = list(
        session.scalars(
            select(Interaction).where(
                Interaction.id.in_(list(duplicate_ids)),
                Interaction.org_id == org_id,
                Interaction.deleted_at.is_(None),
            )
        )
    )
    by_id = {row.id: row for row in rows}
    missing = [str(dup_id) for dup_id in duplicate_ids if dup_id not in by_id]
    if missing:
        raise ServiceError(
            404,
            "DUPLICATE_NOT_FOUND",
            "some duplicate interactions were not found or are already merged",
            missing=missing,
        )

    companies = {master.company_id} | {row.company_id for row in rows}
    if len(companies) > 1:
        raise ServiceError(
            422,
            "COMPANY_MISMATCH",
            "all interactions in a merge must belong to the same company",
            company_ids=sorted(str(value) for value in companies),
        )

    similar = dedup.similarity_function(session)
    ordered = sorted(by_id.values(), key=lambda row: (row.occurred_at, str(row.id)))

    # The comparison baseline is the master's summary **before** the merge, so a
    # duplicate that is already contained in the master is not appended, and two
    # near-identical duplicates are each judged against the same text.
    baseline = master.summary or ""
    pieces = [baseline]
    appended: list[uuid.UUID] = []
    for row in ordered:
        text_value = row.summary or ""
        if not text_value.strip():
            continue
        score = 1.0 if text_value == baseline else similar(text_value, baseline)
        if score >= dedup.APPEND_SIMILARITY_THRESHOLD:
            continue
        appended.append(row.id)
        pieces.append(text_value)
    merged_summary = dedup.MERGE_SEPARATOR.join(piece for piece in pieces if piece != "")

    if len(merged_summary) > settings.summary_max_chars:
        raise ServiceError(
            422,
            "SUMMARY_TOO_LONG",
            f"merged summary exceeds {settings.summary_max_chars} characters",
            limit=settings.summary_max_chars,
            length=len(merged_summary),
        )

    durations = [row.duration_minutes for row in ordered if row.duration_minutes is not None]
    if master.duration_minutes is not None:
        durations.append(master.duration_minutes)

    return MergePlan(
        master=master,
        duplicates=ordered,
        summary=merged_summary,
        appended_ids=appended,
        duration_minutes=max(durations) if durations else None,
        next_action=_first_non_empty(master.next_action, *[row.next_action for row in ordered]),
        next_action_due=_first_non_empty(
            master.next_action_due, *[row.next_action_due for row in ordered]
        ),
        lead_id=_first_non_empty(master.lead_id, *[row.lead_id for row in ordered]),
        opportunity_id=_first_non_empty(
            master.opportunity_id, *[row.opportunity_id for row in ordered]
        ),
    )


def merge_interactions(
    session: Session,
    *,
    org_id: uuid.UUID,
    master_id: uuid.UUID,
    duplicate_ids: Sequence[uuid.UUID],
    actor_id: uuid.UUID | None,
    settings: Settings,
    reason: str | None = None,
) -> tuple[MergePlan, uuid.UUID]:
    """Apply :func:`plan_merge` and record one ``merge`` change entry."""
    plan = plan_merge(
        session,
        org_id=org_id,
        master_id=master_id,
        duplicate_ids=duplicate_ids,
        settings=settings,
    )
    master = plan.master
    operation_id = uuid.uuid4()
    before = {
        "summary": master.summary,
        "duration_minutes": master.duration_minutes,
        "next_action": master.next_action,
        "next_action_due": _iso(master.next_action_due),
        "lead_id": _str_or_none(master.lead_id),
        "opportunity_id": _str_or_none(master.opportunity_id),
        "merged_ids": [],
    }
    now = datetime.now(tz=master.occurred_at.tzinfo)
    for row in plan.duplicates:
        row.merged_into_id = master.id
        row.merged_at = now
        row.deleted_at = now
    master.summary = plan.summary
    master.duration_minutes = plan.duration_minutes
    master.next_action = plan.next_action
    master.next_action_due = plan.next_action_due
    master.lead_id = plan.lead_id
    master.opportunity_id = plan.opportunity_id
    session.flush()

    after = {
        "summary": master.summary,
        "duration_minutes": master.duration_minutes,
        "next_action": master.next_action,
        "next_action_due": _iso(master.next_action_due),
        "lead_id": _str_or_none(master.lead_id),
        "opportunity_id": _str_or_none(master.opportunity_id),
        "merged_ids": [str(row.id) for row in plan.duplicates],
        "appended_ids": [str(value) for value in plan.appended_ids],
    }
    changelog.get_recorder()(
        session,
        "crm.interaction",
        master.id,
        "merge",
        before,
        after,
        actor_id,
        reason,
        operation_id,
        org_id,
    )
    return plan, operation_id


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _str_or_none(value: Any) -> str | None:
    return None if value is None else str(value)
