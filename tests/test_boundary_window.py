"""AC1: a 9-minute gap is a duplicate, an 11-minute gap is not."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from crm.config import Settings
from crm.dedup import interaction as dedup

BASE = datetime(2026, 3, 2, 9, 0, tzinfo=timezone.utc)


def _identical_or_zero(left: str, right: str) -> float:
    """Stand-in for pg_trgm on the pure-rule tests.

    The window tests assert on *time*, so the summary side is pinned to the
    identical-text shortcut; the real pg_trgm path is covered by the API and
    SQL tests in ``test_batch_hints.py`` / ``test_merge.py``.
    """
    return 1.0 if left == right else 0.0
COMPANY = uuid.UUID("33333333-3333-4333-8333-333333333333")
CONTACT = uuid.UUID("44444444-4444-4444-8444-444444444444")


def draft(minutes_after: int, summary: str = "到访沟通年度合作方案") -> dedup.Draft:
    return dedup.Draft(
        company_id=COMPANY,
        contact_id=CONTACT,
        type="visit",
        occurred_at=BASE + timedelta(minutes=minutes_after),
        summary=summary,
    )


def settings(**overrides) -> Settings:
    base = Settings.from_env()
    return Settings(
        dup_minutes=overrides.get("dup_minutes", base.dup_minutes),
        dup_similarity=overrides.get("dup_similarity", base.dup_similarity),
        summary_max_chars=base.summary_max_chars,
        max_span_days=base.max_span_days,
    )


def test_default_window_is_ten_minutes():
    assert settings().dup_minutes == 10


@pytest.mark.parametrize("gap_minutes,expected", [(9, True), (10, True), (11, False), (15, False)])
def test_window_boundary_is_inclusive_at_ten_minutes(gap_minutes: int, expected: bool):
    cfg = settings()
    left = draft(0)
    right = draft(gap_minutes)
    assert (
        dedup.is_duplicate_pair(
            left,
            right,
            window_minutes=cfg.dup_minutes,
            threshold=cfg.dup_similarity,
            similarity=_identical_or_zero,
        )
        is expected
    )


def test_nine_minutes_is_duplicate_eleven_is_not():
    """The literal AC1 statement, in one assertion pair."""
    cfg = settings()
    nine = dedup.is_duplicate_pair(
        draft(0),
        draft(9),
        window_minutes=cfg.dup_minutes,
        threshold=cfg.dup_similarity,
        similarity=_identical_or_zero,
    )
    eleven = dedup.is_duplicate_pair(
        draft(0),
        draft(11),
        window_minutes=cfg.dup_minutes,
        threshold=cfg.dup_similarity,
        similarity=_identical_or_zero,
    )
    assert nine is True
    assert eleven is False


def test_window_follows_the_environment_variable(monkeypatch):
    monkeypatch.setenv("CRM_INTERACTION_DUP_MINUTES", "15")
    assert Settings.from_env().dup_minutes == 15
    cfg = Settings.from_env()
    assert dedup.is_duplicate_pair(
        draft(0),
        draft(11),
        window_minutes=cfg.dup_minutes,
        threshold=cfg.dup_similarity,
        similarity=_identical_or_zero,
    )


def test_other_conditions_still_block_the_match():
    cfg = settings()
    base = draft(0)
    other_company = dedup.Draft(
        company_id=uuid.uuid4(),
        contact_id=CONTACT,
        type="visit",
        occurred_at=BASE + timedelta(minutes=5),
        summary=base.summary,
    )
    other_contact = dedup.Draft(
        company_id=COMPANY,
        contact_id=uuid.uuid4(),
        type="visit",
        occurred_at=BASE + timedelta(minutes=5),
        summary=base.summary,
    )
    other_type = dedup.Draft(
        company_id=COMPANY,
        contact_id=CONTACT,
        type="call",
        occurred_at=BASE + timedelta(minutes=5),
        summary=base.summary,
    )
    other_text = dedup.Draft(
        company_id=COMPANY,
        contact_id=CONTACT,
        type="visit",
        occurred_at=BASE + timedelta(minutes=5),
        summary="完全不相关的一段纪要内容",
    )
    for candidate in (other_company, other_contact, other_type, other_text):
        assert not dedup.is_duplicate_pair(
            base,
            candidate,
            window_minutes=cfg.dup_minutes,
            threshold=cfg.dup_similarity,
            similarity=_identical_or_zero,
        )


def test_both_contacts_empty_counts_as_equal():
    cfg = settings()
    left = dedup.Draft(COMPANY, None, "visit", BASE, "电话沟通续约")
    right = dedup.Draft(COMPANY, None, "visit", BASE + timedelta(minutes=4), "电话沟通续约")
    assert dedup.is_duplicate_pair(
        left,
        right,
        window_minutes=cfg.dup_minutes,
        threshold=cfg.dup_similarity,
        similarity=_identical_or_zero,
    )


def test_one_contact_empty_is_not_equal():
    cfg = settings()
    left = dedup.Draft(COMPANY, None, "visit", BASE, "电话沟通续约")
    right = dedup.Draft(COMPANY, CONTACT, "visit", BASE, "电话沟通续约")
    assert not dedup.is_duplicate_pair(
        left,
        right,
        window_minutes=cfg.dup_minutes,
        threshold=cfg.dup_similarity,
        similarity=_identical_or_zero,
    )


def test_pair_reason_explains_the_gap():
    cfg = settings()
    reason = dedup.pair_reason(
        draft(0),
        draft(11),
        window_minutes=cfg.dup_minutes,
        threshold=cfg.dup_similarity,
        similarity=_identical_or_zero,
    )
    assert reason["duplicate"] is False
    assert reason["checks"]["within_window"] is False
    assert reason["checks"]["same_company"] is True
    assert reason["gap_seconds"] == 660