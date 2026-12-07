"""crm_interaction + crm_change_log + pg_trgm

Revision ID: 0001_crm_interaction
Revises:
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_crm_interaction"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The duplicate rule needs pg_trgm.similarity(); a database without it is a
    # hard error (503 SIMILARITY_UNAVAILABLE), never a silent downgrade.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "crm_interaction",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("contact_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("next_action", sa.String(length=200), nullable=True),
        sa.Column("next_action_due", sa.Date(), nullable=True),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("opportunity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=True),
        sa.Column("merged_into_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("merged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_crm_interaction_dedup",
        "crm_interaction",
        ["org_id", "company_id", "type", "occurred_at"],
    )
    op.create_index("ix_crm_interaction_contact", "crm_interaction", ["contact_id"])
    op.create_index("ix_crm_interaction_deleted", "crm_interaction", ["deleted_at"])
    # Trigram GIN on summary makes the similarity side of the scan cheap once
    # a company has more than a few thousand interactions.
    op.execute(
        "CREATE INDEX ix_crm_interaction_summary_trgm "
        "ON crm_interaction USING gin (summary gin_trgm_ops)"
    )

    op.create_table(
        "crm_change_log",
        sa.Column("seq", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("object_type", sa.String(length=64), nullable=False),
        sa.Column("object_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("before", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("after", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_crm_change_log_object", "crm_change_log", ["object_type", "object_id"])
    op.create_index("ix_crm_change_log_operation", "crm_change_log", ["operation_id"])


def downgrade() -> None:
    op.drop_index("ix_crm_change_log_operation", table_name="crm_change_log")
    op.drop_index("ix_crm_change_log_object", table_name="crm_change_log")
    op.drop_table("crm_change_log")
    op.execute("DROP INDEX IF EXISTS ix_crm_interaction_summary_trgm")
    op.drop_index("ix_crm_interaction_deleted", table_name="crm_interaction")
    op.drop_index("ix_crm_interaction_contact", table_name="crm_interaction")
    op.drop_index("ix_crm_interaction_dedup", table_name="crm_interaction")
    op.drop_table("crm_interaction")