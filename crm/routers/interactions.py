"""Interaction endpoints: create, batch create, duplicate scan, merge."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from crm import services
from crm.config import Settings
from crm.db import get_session
from crm.dedup import interaction as dedup
from crm.deps import MERGE_PERMISSION, Actor, get_actor, require_permission
from crm.models import Interaction
from crm.schemas import (
    DuplicateGroup,
    DuplicateMember,
    DuplicatesOut,
    InteractionBatchIn,
    InteractionBatchOut,
    InteractionCreateOut,
    InteractionIn,
    InteractionOut,
    MergeIn,
    MergeOut,
)

router = APIRouter(prefix="/api/crm/interactions", tags=["crm-interactions"])


def _settings() -> Settings:
    return Settings.from_env()


def _to_input(payload: InteractionIn) -> services.InteractionInput:
    return services.InteractionInput(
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
        site_id=payload.site_id,
    )



@router.post("", status_code=status.HTTP_201_CREATED, response_model=InteractionCreateOut)
def create_interaction(
    payload: InteractionIn,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    settings: Settings = Depends(_settings),
) -> InteractionCreateOut:
    """Create one interaction; the write is never blocked by a duplicate.

    ``possible_duplicate_ids`` lists existing interactions the new row
    duplicates under the rule in :mod:`crm.dedup.interaction`.
    """
    try:
        row, hints = services.create_interaction(
            session,
            _to_input(payload),
            org_id=actor.org_id,
            actor_id=actor.actor_id,
            settings=settings,
        )
    except dedup.SimilarityUnavailable as exc:
        # No pg_trgm: refuse rather than answer with a different rule.
        raise HTTPException(status_code=503, detail={"code": "SIMILARITY_UNAVAILABLE", "message": str(exc)}) from exc
    return InteractionCreateOut(
        item=InteractionOut.model_validate(row),
        possible_duplicate_ids=hints,
    )


@router.post("/batch", status_code=status.HTTP_201_CREATED, response_model=InteractionBatchOut)
def create_interactions_batch(
    payload: InteractionBatchIn,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    settings: Settings = Depends(_settings),
) -> InteractionBatchOut:
    """Create several interactions; the hint is returned per item."""
    try:
        created = services.create_batch(
            session,
            [_to_input(item) for item in payload.items],
            org_id=actor.org_id,
            actor_id=actor.actor_id,
            settings=settings,
        )
    except dedup.SimilarityUnavailable as exc:
        raise HTTPException(status_code=503, detail={"code": "SIMILARITY_UNAVAILABLE", "message": str(exc)}) from exc
    items = [
        InteractionCreateOut(item=InteractionOut.model_validate(row), possible_duplicate_ids=hints)
        for row, hints in created
    ]
    return InteractionBatchOut(items=items, created=len(items))


@router.get("/duplicates", response_model=DuplicatesOut)
def list_duplicates(
    company_id: uuid.UUID = Query(...),
    occurred_from: datetime = Query(...),
    occurred_to: datetime = Query(...),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    settings: Settings = Depends(_settings),
) -> DuplicatesOut:
    """Grouped duplicates for one company inside a time range.

    The range may not exceed ``CRM_DUPLICATES_MAX_SPAN_DAYS`` (90 days). The
    group membership is the transitive closure of matching pairs; each group
    also reports the strongest pairwise similarity it was built from.
    """
    if occurred_from.tzinfo is None or occurred_to.tzinfo is None:
        raise HTTPException(
            status_code=422,
            detail={"code": "RANGE_REQUIRES_TZ", "message": "occurred_from/occurred_to must carry a timezone offset"},
        )
    if occurred_to < occurred_from:
        raise HTTPException(
            status_code=422,
            detail={"code": "RANGE_INVALID", "message": "occurred_to must not precede occurred_from"},
        )
    span = occurred_to - occurred_from
    max_span = timedelta(days=settings.max_span_days)
    if span > max_span:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "RANGE_TOO_WIDE",
                "message": f"the time range may not exceed {settings.max_span_days} days",
                "limit_days": settings.max_span_days,
                "requested_days": span.total_seconds() / 86400,
            },
        )

    try:
        pairs = dedup.duplicate_pairs(
            session,
            org_id=actor.org_id,
            company_id=company_id,
            occurred_from=occurred_from,
            occurred_to=occurred_to,
            settings=settings,
        )
    except dedup.SimilarityUnavailable as exc:
        raise HTTPException(status_code=503, detail={"code": "SIMILARITY_UNAVAILABLE", "message": str(exc)}) from exc

    scanned = session.execute(
        text(
            """
            select count(*) from crm_interaction
            where org_id = :org_id and company_id = :company_id
              and deleted_at is null
              and occurred_at between :lo and :hi
            """
        ),
        {"org_id": actor.org_id, "company_id": company_id, "lo": occurred_from, "hi": occurred_to},
    ).scalar_one()

    grouped = dedup.group_pairs(pairs)
    if not grouped:
        return DuplicatesOut(
            company_id=company_id,
            occurred_from=occurred_from,
            occurred_to=occurred_to,
            span_days=span.total_seconds() / 86400,
            window_minutes=settings.dup_minutes,
            similarity_threshold=settings.dup_similarity,
            groups=[],
            scanned=int(scanned),
        )

    member_ids = {member for group in grouped for member in group}
    rows = {
        row.id: row
        for row in session.scalars(select(Interaction).where(Interaction.id.in_(list(member_ids))))
    }
    scores: dict[frozenset[uuid.UUID], float] = {}
    for left, right in pairs:
        key = frozenset((left, right))
        scores[key] = dedup_best_score(session, settings, rows[left], rows[right])

    groups: list[DuplicateGroup] = []
    for members in grouped:
        member_rows = sorted((rows[value] for value in members), key=lambda row: (row.occurred_at, str(row.id)))
        best = 0.0
        for index, left in enumerate(member_rows):
            for right in member_rows[index + 1 :]:
                best = max(best, scores.get(frozenset((left.id, right.id)), 0.0))
        groups.append(
            DuplicateGroup(
                company_id=member_rows[0].company_id,
                type=member_rows[0].type,
                contact_id=member_rows[0].contact_id,
                member_ids=[row.id for row in member_rows],
                members=[
                    DuplicateMember(
                        id=row.id,
                        occurred_at=row.occurred_at,
                        summary=row.summary,
                        duration_minutes=row.duration_minutes,
                        source=row.source,
                        contact_id=row.contact_id,
                        type=row.type,
                    )
                    for row in member_rows
                ],
                earliest=member_rows[0].occurred_at,
                latest=member_rows[-1].occurred_at,
                span_seconds=(member_rows[-1].occurred_at - member_rows[0].occurred_at).total_seconds(),
                max_pairwise_similarity=best,
            )
        )
    groups.sort(key=lambda group: group.earliest)
    return DuplicatesOut(
        company_id=company_id,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        span_days=span.total_seconds() / 86400,
        window_minutes=settings.dup_minutes,
        similarity_threshold=settings.dup_similarity,
        groups=groups,
        scanned=int(scanned),
    )


def dedup_best_score(session: Session, settings: Settings, left: Interaction, right: Interaction) -> float:
    """Similarity of two summaries using the connection's implementation."""
    if left.summary == right.summary:
        return 1.0
    return float(dedup.similarity_function(session)(left.summary, right.summary))


@router.post("/merge", response_model=MergeOut)
def merge(
    payload: MergeIn,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_actor),
    settings: Settings = Depends(_settings),
) -> MergeOut:
    """Merge duplicates into ``master_id`` (permission ``crm.interaction.merge``)."""
    require_permission(actor, MERGE_PERMISSION)
    try:
        plan, operation_id = services.merge_interactions(
            session,
            org_id=actor.org_id,
            master_id=payload.master_id,
            duplicate_ids=payload.duplicate_ids,
            actor_id=actor.actor_id,
            settings=settings,
            reason=payload.reason,
        )
    except services.ServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.payload()) from exc
    except dedup.SimilarityUnavailable as exc:
        raise HTTPException(status_code=503, detail={"code": "SIMILARITY_UNAVAILABLE", "message": str(exc)}) from exc
    return MergeOut(
        master=InteractionOut.model_validate(plan.master),
        merged_ids=[row.id for row in plan.duplicates],
        appended_ids=plan.appended_ids,
        operation_id=operation_id,
        summary=plan.summary,
        duration_minutes=plan.duration_minutes,
        next_action=plan.next_action,
        next_action_due=plan.next_action_due,
        lead_id=plan.lead_id,
        opportunity_id=plan.opportunity_id,
        separator=dedup.MERGE_SEPARATOR,
    )