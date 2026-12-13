"""Add native collection events without changing existing webhook bindings."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0029_mcp_events"
down_revision = "0028_video_task_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    time = sa.DateTime(timezone=True)
    op.add_column("collection_subscriptions", sa.Column("mcp_cutover_at", time))
    op.create_table(
        "mcp_subscriptions",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "collection_subscription_id",
            sa.Uuid,
            sa.ForeignKey("collection_subscriptions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "api_key_id", sa.Uuid, sa.ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("target_digest", sa.LargeBinary, nullable=False),
        sa.Column("callback_url_encrypted", sa.LargeBinary),
        sa.Column("signing_secret_encrypted", sa.LargeBinary),
        sa.Column("created_at", time, nullable=False, server_default=sa.func.now()),
        sa.Column("renewed_at", time, nullable=False),
        sa.Column("expires_at", time, nullable=False),
        sa.Column("cancelled_at", time),
    )
    active = sa.text("cancelled_at IS NULL")
    op.create_index(
        "ix_mcp_active_folder",
        "mcp_subscriptions",
        ["collection_subscription_id", "expires_at"],
        postgresql_where=active,
    )
    op.create_index(
        "ix_mcp_active_target",
        "mcp_subscriptions",
        ["api_key_id", "collection_subscription_id", "target_digest"],
        unique=True,
        postgresql_where=active,
    )
    op.create_table(
        "mcp_deliveries",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "event_id",
            sa.Uuid,
            sa.ForeignKey("collection_processing.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "subscription_id",
            sa.Uuid,
            sa.ForeignKey("mcp_subscriptions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("state", sa.Text, nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("next_attempt_at", time, nullable=False, server_default=sa.func.now()),
        sa.Column("lease_until", time),
        sa.Column("http_status", sa.Integer),
        sa.Column("last_error", sa.Text),
        sa.Column("created_at", time, nullable=False, server_default=sa.func.now()),
        sa.Column("last_attempt_at", time),
        sa.Column("delivered_at", time),
        sa.UniqueConstraint("event_id", "subscription_id", name="uq_mcp_delivery_target"),
    )
    op.create_index(
        "ix_mcp_delivery_due",
        "mcp_deliveries",
        ["next_attempt_at"],
        postgresql_where=sa.text("state IN ('pending','retrying','sending')"),
    )
    op.create_index(
        "ix_mcp_delivery_subscription", "mcp_deliveries", ["subscription_id", "created_at"]
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
    IF EXISTS (SELECT FROM mcp_subscriptions) OR EXISTS
       (SELECT FROM collection_subscriptions WHERE mcp_cutover_at IS NOT NULL) THEN
       RAISE EXCEPTION 'Roll back routing first and retain native event data';
    END IF; END $$""")
    op.drop_table("mcp_deliveries")
    op.drop_table("mcp_subscriptions")
    op.drop_column("collection_subscriptions", "mcp_cutover_at")
