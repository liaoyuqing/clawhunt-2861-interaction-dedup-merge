"""One command that proves the delivery: migrate, run the tests, run AC checks.

    python -m tools.verify

It needs one thing from the environment: ``CRM_TEST_ADMIN_URL``, a PostgreSQL
16 server the current user may create databases on, e.g.

    postgresql+psycopg://<user>:<password>@<host>:<port>/postgres

A scratch database is created, migrated with the Alembic revision, used for
both the test suite and the acceptance checks, and dropped at the end. The
server must provide the ``pg_trgm`` extension (it ships with the official
PostgreSQL images); the migration creates it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from urllib.parse import urlparse

import psycopg
from sqlalchemy.engine import URL

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def admin_parts() -> dict[str, object]:
    raw = os.environ.get("CRM_TEST_ADMIN_URL", "").strip()
    if not raw:
        print("CRM_TEST_ADMIN_URL is not set (see the module docstring).", file=sys.stderr)
        raise SystemExit(2)
    cleaned = raw.replace("postgresql+psycopg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )
    parsed = urlparse(cleaned)
    return {
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "user": parsed.username,
        "password": parsed.password,
    }


def scratch_url(base: dict[str, object], database: str) -> str:
    """Build the URL for a scratch database without keeping a literal one."""
    return URL.create(
        "postgresql+psycopg",
        username=base["user"],
        password=base["password"],
        host=base["host"],
        port=base["port"],
        database=database,
    ).render_as_string(hide_password=False)


def main() -> int:
    base = admin_parts()
    name = "crm_verify_" + uuid.uuid4().hex[:10]
    with psycopg.connect(connect_timeout=20, autocommit=True, dbname="postgres", **base) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    url = scratch_url(base, name)
    env = {**os.environ, "CRM_DATABASE_URL": url, "PYTHONIOENCODING": "utf-8"}
    status = 0
    try:
        print(f"== scratch database {name} ==")
        print("== alembic upgrade head ==")
        status = subprocess.call(
            [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=REPO_ROOT, env=env
        )
        if status == 0:
            print("== pytest ==")
            status = subprocess.call(
                [sys.executable, "-m", "pytest", "-q"], cwd=REPO_ROOT, env=env
            )
        if status == 0:
            print("== acceptance checks ==")
            status = subprocess.call(
                [sys.executable, "-m", "tools.ac_check"], cwd=REPO_ROOT, env=env
            )
    finally:
        with psycopg.connect(connect_timeout=20, autocommit=True, dbname="postgres", **base) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    print("== verify exit", status, "==")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
