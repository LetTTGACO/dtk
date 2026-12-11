"""Persist public collection subscriptions and already-seen works."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017_collection_subscriptions"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "collection_subscriptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("collection_id", sa.Text(), nullable=False),
        sa.Column("label", sa.Text()),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_task_id", sa.Uuid()),
        sa.Column("last_scan_at", sa.DateTime(timezone=True)),
        sa.Column("baseline_at", sa.DateTime(timezone=True)),
        sa.Column("completed_task_id", sa.Uuid()),
        sa.Column("items", JSONB(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("new_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.create_index(
        "ix_collection_subscriptions_target",
        "collection_subscriptions",
        ["platform", "collection_id"],
        unique=True,
    )
    op.create_index(
        "ix_collection_subscriptions_due",
        "collection_subscriptions",
        ["next_run_at"],
        postgresql_where=sa.text("enabled"),
    )
    op.create_table(
        "collection_subscription_items",
        sa.Column(
            "subscription_id",
            sa.Uuid(),
            sa.ForeignKey("collection_subscriptions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("content_id", sa.Text(), primary_key=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("in_baseline", sa.Boolean(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("collection_subscription_items")
    op.drop_table("collection_subscriptions")
