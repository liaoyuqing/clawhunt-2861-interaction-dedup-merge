"""Runtime configuration.

Everything comes from the environment: no host, database, port or credential
is hard-coded anywhere in the repository, so the same image runs against a
developer database, CI and production without edits.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

#: Environment variable holding the SQLAlchemy URL of the PostgreSQL 16 server.
DATABASE_URL_ENV = "CRM_DATABASE_URL"


def database_url() -> str:
    """SQLAlchemy URL; required, never defaulted."""
    raw = os.environ.get(DATABASE_URL_ENV, "").strip()
    if not raw:
        raise RuntimeError(
            f"{DATABASE_URL_ENV} is not set; point it at a PostgreSQL 16 database "
            "(for example postgresql+psycopg://<user>:<password>@<host>:<port>/<db>)"
        )
    return raw


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def interaction_dup_minutes() -> int:
    """``CRM_INTERACTION_DUP_MINUTES``: duplicate window in minutes (10)."""
    return _int("CRM_INTERACTION_DUP_MINUTES", 10)


def interaction_dup_similarity() -> float:
    """``CRM_INTERACTION_DUP_SIMILARITY``: pg_trgm cut-off (0.85)."""
    return _float("CRM_INTERACTION_DUP_SIMILARITY", 0.85)


def interaction_summary_max_chars() -> int:
    """``CRM_INTERACTION_SUMMARY_MAX_CHARS``: merged summary ceiling (5000)."""
    return _int("CRM_INTERACTION_SUMMARY_MAX_CHARS", 5000)


def duplicates_max_span_days() -> int:
    """``CRM_DUPLICATES_MAX_SPAN_DAYS``: hard cap for the scan (90 days)."""
    return _int("CRM_DUPLICATES_MAX_SPAN_DAYS", 90)


@dataclass(frozen=True)
class Settings:
    dup_minutes: int
    dup_similarity: float
    summary_max_chars: int
    max_span_days: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            dup_minutes=interaction_dup_minutes(),
            dup_similarity=interaction_dup_similarity(),
            summary_max_chars=interaction_summary_max_chars(),
            max_span_days=duplicates_max_span_days(),
        )
