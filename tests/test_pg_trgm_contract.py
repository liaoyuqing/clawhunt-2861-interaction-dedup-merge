"""Contract with the database: pg_trgm is present and behaves as assumed.

These tests do not re-implement the trigram maths. They assert the properties
the rule depends on, measured against the extension itself, so a future
schema or image change that removed pg_trgm fails here rather than silently
changing which interactions count as duplicates.
"""

from __future__ import annotations

import psycopg
import pytest
from sqlalchemy import text

from crm.dedup import interaction as dedup


def test_extension_is_installed_after_migration(session):
    row = session.execute(
        text("select extversion from pg_extension where extname = 'pg_trgm'")
    ).first()
    assert row is not None, "the Alembic migration must create pg_trgm"
    assert row.extversion


@pytest.mark.parametrize(
    "left,right,band",
    [
        ("活动签到：张总到场", "活动签到：张总到场", "identical"),
        ("活动签到 张总 李总 王总", "活动签到 张总 李总 王总 赵", "above"),
        ("活动签到 张总 李总 王总 赵总", "活动签到 张总 李总 王总 赵总 钱总", "at_threshold"),
        ("会员空间平台", "会员空间", "below"),
        ("活动签到 张总 李总 王总", "活动签到 张总 李总 王总 赵总", "below"),
        ("A", "B", "below"),
    ],
)
def test_similarity_lands_on_the_expected_side_of_the_threshold(session, left, right, band):
    score = float(
        session.execute(text("select similarity(:a, :b)"), {"a": left, "b": right}).scalar_one()
    )
    if band == "identical":
        assert score == pytest.approx(1.0)
    elif band == "above":
        assert score > 0.85, f"{left!r} vs {right!r} scored {score}"
    elif band == "at_threshold":
        # The cut-off is inclusive; this pair measures 0.8500.
        assert score == pytest.approx(0.85, abs=1e-6)
    else:
        assert score < 0.85, f"{left!r} vs {right!r} scored {score}"


def test_similarity_is_symmetric(session):
    pairs = [("活动签到：张总到场", "活动签到：张总到场了"), ("abc", "abd")]
    for left, right in pairs:
        forward = float(
            session.execute(text("select similarity(:a, :b)"), {"a": left, "b": right}).scalar_one()
        )
        backward = float(
            session.execute(text("select similarity(:a, :b)"), {"a": right, "b": left}).scalar_one()
        )
        assert forward == pytest.approx(backward)


def test_similarity_function_uses_the_sql_extension(session):
    similarity = dedup.similarity_function(session)
    expected = float(
        session.execute(
            text("select similarity(:a, :b)"),
            {"a": "活动签到 张总 李总 王总", "b": "活动签到 张总 李总 王总 赵"},
        ).scalar_one()
    )
    assert similarity("活动签到 张总 李总 王总", "活动签到 张总 李总 王总 赵") == pytest.approx(expected)


def test_missing_extension_raises_and_endpoint_answers_503(scratch_database, headers, monkeypatch):
    """Drop pg_trgm in a scratch copy and prove the service refuses to guess."""
    import os

    from alembic import command
    from alembic.config import Config
    from fastapi.testclient import TestClient

    from crm import db as crm_db
    from crm.app import create_app
    from tests.conftest import REPO_ROOT
    from tests.helpers import new_uuid, payload

    target = scratch_database["connect"]
    name = target["dbname"] + "_nopg"
    admin = {**target, "dbname": "postgres"}
    with psycopg.connect(connect_timeout=20, autocommit=True, **admin) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}"')
    url = (
        f"postgresql+psycopg://{target['user']}:{target['password']}@"
        f"{target['host']}:{target['port']}/{name}"
    )
    previous = os.environ.get("CRM_DATABASE_URL")
    os.environ["CRM_DATABASE_URL"] = url
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(REPO_ROOT, "alembic"))
    command.upgrade(cfg, "head")
    with psycopg.connect(connect_timeout=20, autocommit=True, **{**target, "dbname": name}) as conn:
        conn.execute("DROP EXTENSION pg_trgm CASCADE")
        conn.execute("DROP INDEX IF EXISTS ix_crm_interaction_summary_trgm")
    crm_db.reset_engine()
    try:
        client = TestClient(create_app())
        response = client.post(
            "/api/crm/interactions",
            json=payload(company_id=new_uuid()),
            headers=headers,
        )
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "SIMILARITY_UNAVAILABLE"
        assert "pg_trgm" in response.json()["detail"]["message"]
    finally:
        crm_db.reset_engine()
        if previous is None:
            os.environ.pop("CRM_DATABASE_URL", None)
        else:
            os.environ["CRM_DATABASE_URL"] = previous
        with psycopg.connect(connect_timeout=20, autocommit=True, **admin) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')