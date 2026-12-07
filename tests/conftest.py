"""Test fixtures.

Every test runs against a real PostgreSQL 16 server: a scratch database is
created there, the Alembic migration is applied to it, and the database is
dropped afterwards. Nothing is mocked at the database level, because the rule
under test *is* a SQL predicate (``pg_trgm.similarity``).

Point ``CRM_TEST_ADMIN_URL`` at a server the test user may create databases
on. The scratch database name is random per session, so parallel runs and
leftovers do not collide.
"""

from __future__ import annotations

import os
import uuid
from urllib.parse import urlparse

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def admin_url() -> str:
    raw = os.environ.get("CRM_TEST_ADMIN_URL", "").strip()
    if not raw:
        pytest.skip("set CRM_TEST_ADMIN_URL to a PostgreSQL 16 server that allows CREATE DATABASE")
    return raw


def split_sqlalchemy_url(url: str) -> dict[str, object]:
    """Turn a SQLAlchemy URL into ``psycopg.connect`` keyword arguments."""
    cleaned = url.replace("postgresql+psycopg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )
    parsed = urlparse(cleaned)
    return {
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "user": parsed.username,
        "password": parsed.password,
        "dbname": (parsed.path or "/postgres").lstrip("/") or "postgres",
    }


def make_database(base: dict[str, object], suffix: str = "") -> tuple[str, str]:
    """Create an empty database; return its SQLAlchemy URL and its name."""
    name = "crm_it_" + uuid.uuid4().hex[:12] + suffix
    admin = {**base, "dbname": "postgres"}
    with psycopg.connect(connect_timeout=20, autocommit=True, **admin) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    url = (
        f"postgresql+psycopg://{base['user']}:{base['password']}@"
        f"{base['host']}:{base['port']}/{name}"
    )
    return url, name


def migrate(url: str) -> None:
    previous = os.environ.get("CRM_DATABASE_URL")
    os.environ["CRM_DATABASE_URL"] = url
    from crm import db as crm_db

    crm_db.reset_engine()
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(REPO_ROOT, "alembic"))
    command.upgrade(cfg, "head")
    if previous is None:
        os.environ.pop("CRM_DATABASE_URL", None)
    else:
        os.environ["CRM_DATABASE_URL"] = previous
    crm_db.reset_engine()


def drop_database(base: dict[str, object], name: str) -> None:
    admin = {**base, "dbname": "postgres"}
    with psycopg.connect(connect_timeout=20, autocommit=True, **admin) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def scratch_database():
    """A throw-away database migrated to head."""
    base = split_sqlalchemy_url(admin_url())
    url, name = make_database(base)
    migrate(url)
    previous = os.environ.get("CRM_DATABASE_URL")
    os.environ["CRM_DATABASE_URL"] = url
    try:
        yield {"url": url, "name": name, "connect": {**base, "dbname": name}}
    finally:
        from crm import db as crm_db

        crm_db.reset_engine()
        if previous is None:
            os.environ.pop("CRM_DATABASE_URL", None)
        else:
            os.environ["CRM_DATABASE_URL"] = previous
        drop_database(base, name)


@pytest.fixture(scope="session")
def migrated_url(scratch_database):
    return scratch_database["url"]


@pytest.fixture()
def clean_db(scratch_database):
    """Empty both tables before each test and drop the engine cache."""
    from crm import db as crm_db

    crm_db.reset_engine()
    with psycopg.connect(connect_timeout=20, autocommit=True, **scratch_database["connect"]) as conn:
        conn.execute("TRUNCATE crm_interaction, crm_change_log")
    yield


@pytest.fixture()
def client(clean_db):
    from crm.app import create_app

    return TestClient(create_app())


@pytest.fixture()
def org_id() -> uuid.UUID:
    return uuid.UUID("11111111-1111-4111-8111-111111111111")


@pytest.fixture()
def headers(org_id):
    return {
        "X-Org-Id": str(org_id),
        "X-Actor-Id": "22222222-2222-4222-8222-222222222222",
        "X-Permissions": "crm.interaction.write,crm.interaction.merge",
    }


@pytest.fixture()
def session(clean_db, migrated_url):
    from crm import db as crm_db

    db_session = crm_db.session_factory()()
    try:
        yield db_session
    finally:
        db_session.close()


def table_count(db_session, table: str) -> int:
    return int(db_session.execute(text(f"select count(*) from {table}")).scalar_one())
