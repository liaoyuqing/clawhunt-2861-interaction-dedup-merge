"""Duplicate-detection rule for CRM interactions.

Five conditions, all of which must hold:

1. ``company_id`` is the same;
2. ``contact_id`` is the same, **or both rows have no contact**;
3. ``type`` is the same;
4. ``occurred_at`` differs by at most ``CRM_INTERACTION_DUP_MINUTES`` minutes
   (default 10, inclusive at the boundary: a 10:00 gap still matches);
5. the summaries are byte-identical, or ``pg_trgm.similarity`` is at least
   ``CRM_INTERACTION_DUP_SIMILARITY`` (default 0.85).

The rule is deliberately executed by PostgreSQL - both as a SQL predicate and
through ``similarity()`` - because pg_trgm's trigram extraction is not
something an application reimplementation can match bit-for-bit on non-ASCII
text (measured: ``show_trgm`` emits hex trigrams for multibyte characters). A
second, subtly different implementation would mean a duplicate reported in one
environment and missed in another, so a database without the extension is a
hard error (:class:`SimilarityUnavailable`) rather than a silent downgrade.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from crm.config import Settings

#: Separator inserted between the master summary and an appended one.
MERGE_SEPARATOR = "——"

#: A duplicate whose summary is at least this similar to the master's is not
#: appended again - it is already contained in the master text.
APPEND_SIMILARITY_THRESHOLD = 0.99


class SimilarityUnavailable(RuntimeError):
    """The database lacks ``pg_trgm``, so the rule cannot be evaluated.

    Raised instead of degrading to a Python approximation; the message names
    the fix so the operator can act on it.
    """


@dataclass(frozen=True)
class Draft:
    """The fields the rule looks at."""

    company_id: uuid.UUID
    contact_id: uuid.UUID | None
    type: str
    occurred_at: datetime
    summary: str


@dataclass(frozen=True)
class Candidate:
    """An existing interaction the draft duplicates."""

    id: uuid.UUID
    summary: str
    occurred_at: datetime
    similarity: float


class Similarity(Protocol):
    def __call__(self, left: str, right: str) -> float: ...


def contacts_match(left: uuid.UUID | None, right: uuid.UUID | None) -> bool:
    """Same contact, or both rows without a contact."""
    return left == right


def within_window(left: datetime, right: datetime, window_minutes: int) -> bool:
    """``True`` when the two instants are at most ``window_minutes`` apart."""
    if window_minutes < 0:
        raise ValueError("window_minutes must be >= 0")
    return abs(left - right) <= timedelta(minutes=window_minutes)


def summaries_match(left: str, right: str, similarity: Similarity, threshold: float) -> bool:
    """Identical summaries always match; otherwise ``similarity >= threshold``.

    The identical shortcut also settles the two-empty-summary case, which
    pg_trgm reports as 0.0 but which is unambiguously the same thing recorded
    twice.
    """
    if left == right:
        return True
    if not left or not right:
        return False
    return similarity(left, right) >= threshold


def is_duplicate_pair(
    left: Draft,
    right: Draft,
    *,
    window_minutes: int,
    threshold: float,
    similarity: Similarity,
) -> bool:
    """Apply the whole rule to one pair."""
    if left.company_id != right.company_id:
        return False
    if not contacts_match(left.contact_id, right.contact_id):
        return False
    if left.type != right.type:
        return False
    if not within_window(left.occurred_at, right.occurred_at, window_minutes):
        return False
    return summaries_match(left.summary, right.summary, similarity, threshold)


def pair_reason(
    left: Draft,
    right: Draft,
    *,
    window_minutes: int,
    threshold: float,
    similarity: Similarity,
) -> dict[str, object]:
    """Explain why a pair did or did not match."""
    gap_seconds = abs((left.occurred_at - right.occurred_at).total_seconds())
    checks = {
        "same_company": left.company_id == right.company_id,
        "same_contact": contacts_match(left.contact_id, right.contact_id),
        "same_type": left.type == right.type,
        "within_window": within_window(left.occurred_at, right.occurred_at, window_minutes),
        "summary_match": summaries_match(left.summary, right.summary, similarity, threshold),
    }
    return {
        "checks": checks,
        "gap_seconds": gap_seconds,
        "similarity": similarity(left.summary, right.summary),
        "duplicate": all(checks.values()),
    }


# ---------------------------------------------------------------------------
# Database-backed access
# ---------------------------------------------------------------------------


def has_pg_trgm(session: Session) -> bool:
    """Whether the connected database has the ``pg_trgm`` extension."""
    row = session.execute(text("select 1 from pg_extension where extname = 'pg_trgm'")).first()
    return row is not None


def similarity_function(session: Session) -> Similarity:
    """``pg_trgm.similarity`` bound to this session.

    Raises :class:`SimilarityUnavailable` when the extension is missing.
    """
    if not has_pg_trgm(session):
        raise SimilarityUnavailable(
            "this database has no pg_trgm extension, so interaction duplicates "
            "cannot be evaluated; run CREATE EXTENSION pg_trgm (the Alembic "
            "migration does it) and retry"
        )

    def sql_similarity(left: str, right: str) -> float:
        value = session.execute(
            text("select similarity(:a, :b)"),
            {"a": left, "b": right},
        ).scalar_one()
        return float(value)

    return sql_similarity


_STRUCTURAL_SQL = """
    select id, summary, occurred_at
    from crm_interaction
    where org_id = :org_id
      and company_id = :company_id
      and type = :type
      and deleted_at is null
      and contact_id is not distinct from :contact_id
      and occurred_at between :lo and :hi
      and (cast(:excluded as uuid[]) is null or id <> all(cast(:excluded as uuid[])))
    order by occurred_at asc, id asc
"""


_STRUCTURAL_AND_SUMMARY_SQL = """
    select id, summary, occurred_at, similarity(summary, :summary) as score
    from crm_interaction
    where org_id = :org_id
      and company_id = :company_id
      and type = :type
      and deleted_at is null
      and contact_id is not distinct from :contact_id
      and occurred_at between :lo and :hi
      and (summary = :summary or similarity(summary, :summary) >= :threshold)
      and (cast(:excluded as uuid[]) is null or id <> all(cast(:excluded as uuid[])))
    order by occurred_at asc, id asc
"""


def possible_duplicates(
    session: Session,
    draft: Draft,
    settings: Settings,
    *,
    org_id: uuid.UUID,
    exclude_ids: Iterable[uuid.UUID] = (),
) -> list[Candidate]:
    """Existing interactions that ``draft`` duplicates, oldest first.

    ``exclude_ids`` drops rows the caller already knows about.
    """
    similarity_function(session)
    window = timedelta(minutes=settings.dup_minutes)
    rows = session.execute(
        text(_STRUCTURAL_AND_SUMMARY_SQL),
        {
            "org_id": org_id,
            "company_id": draft.company_id,
            "type": draft.type,
            "contact_id": draft.contact_id,
            "lo": draft.occurred_at - window,
            "hi": draft.occurred_at + window,
            "summary": draft.summary,
            "threshold": settings.dup_similarity,
            "excluded": [str(value) for value in exclude_ids] or None,
        },
    ).all()
    return [
        Candidate(
            id=row.id,
            summary=row.summary,
            occurred_at=row.occurred_at,
            similarity=float(row.score),
        )
        for row in rows
    ]


_PAIRS_SQL = """
    select a.id as left_id, b.id as right_id,
           similarity(a.summary, b.summary) as score
    from crm_interaction a
    join crm_interaction b
      on b.org_id = a.org_id
     and b.company_id = a.company_id
     and b.type = a.type
     and b.contact_id is not distinct from a.contact_id
     and b.deleted_at is null
     and b.id > a.id
     and b.occurred_at between :lo and :hi
    where a.org_id = :org_id
      and a.company_id = :company_id
      and a.deleted_at is null
      and a.occurred_at between :lo and :hi
      and abs(extract(epoch from (a.occurred_at - b.occurred_at))) <= :window_seconds
      and (a.summary = b.summary or similarity(a.summary, b.summary) >= :threshold)
"""


def duplicate_pairs(
    session: Session,
    *,
    org_id: uuid.UUID,
    company_id: uuid.UUID,
    occurred_from: datetime,
    occurred_to: datetime,
    settings: Settings,
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """All matching pairs inside the range, for one company."""
    similarity_function(session)
    rows = session.execute(
        text(_PAIRS_SQL),
        {
            "org_id": org_id,
            "company_id": company_id,
            "lo": occurred_from,
            "hi": occurred_to,
            "window_seconds": settings.dup_minutes * 60,
            "threshold": settings.dup_similarity,
        },
    ).all()
    return [(row.left_id, row.right_id) for row in rows]


def group_pairs(pairs: Sequence[tuple[uuid.UUID, uuid.UUID]]) -> list[list[uuid.UUID]]:
    """Transitive closure over matching pairs (union-find).

    Pairwise matching is not transitive (A~B, B~C, A!~C), but a group has to be
    a partition, and merging A+B+C is what an operator wants; the pairwise
    similarities stay visible in the response.
    """
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(node: uuid.UUID) -> uuid.UUID:
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    for left, right in pairs:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    groups: dict[uuid.UUID, list[uuid.UUID]] = {}
    for node in list(parent):
        groups.setdefault(find(node), []).append(node)
    return [members for members in groups.values() if len(members) > 1]
