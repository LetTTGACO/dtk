"""Track collection work and reusable completion channels."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_collection_processing"
down_revision = "0017_collection_subscriptions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "collection_channels",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("url_encrypted", sa.LargeBinary(), nullable=False),
    )
    op.create_index(
        "ix_collection_channels_name", "collection_channels", [sa.text("lower(name)")], unique=True
    )
    op.add_column(
        "collection_subscriptions",
        sa.Column("mode", sa.Text(), server_default="watch", nullable=False),
    )
    op.add_column("collection_subscriptions", sa.Column("channel_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_collection_subscriptions_channel",
        "collection_subscriptions",
        "collection_channels",
        ["channel_id"],
        ["id"],
    )
    op.create_table(
        "collection_processing",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("content_id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("web_url", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("channel_id", sa.Uuid(), sa.ForeignKey("collection_channels.id")),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("failed_stage", sa.Text()),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "next_run_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("task_id", sa.Uuid()),
        sa.Column("download_id", sa.Uuid()),
        sa.Column("transcription_id", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("ready_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["subscription_id", "content_id"],
            [
                "collection_subscription_items.subscription_id",
                "collection_subscription_items.content_id",
            ],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_collection_processing_discovery",
        "collection_processing",
        ["subscription_id", "content_id"],
        unique=True,
    )
    op.create_index(
        "ix_collection_processing_due",
        "collection_processing",
        ["next_run_at"],
        postgresql_where=sa.text("state NOT IN ('done', 'failed')"),
    )


def downgrade() -> None:
    op.drop_table("collection_processing")
    op.drop_constraint(
        "fk_collection_subscriptions_channel", "collection_subscriptions", type_="foreignkey"
    )
    op.drop_column("collection_subscriptions", "channel_id")
    op.drop_column("collection_subscriptions", "mode")
    op.drop_table("collection_channels")
