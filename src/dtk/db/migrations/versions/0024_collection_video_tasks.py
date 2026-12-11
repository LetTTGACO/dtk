"""Associate collection work with durable video material."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0024_collection_video_tasks"
down_revision = "0023_video_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("collection_processing", sa.Column("video_task_id", sa.Uuid()))
    op.add_column("collection_processing", sa.Column("content_kind", sa.Text()))
    op.add_column(
        "video_tasks", sa.Column("revision", sa.Integer(), server_default="1", nullable=False)
    )
    op.create_check_constraint("ck_video_tasks_revision", "video_tasks", "revision >= 1")
    op.create_unique_constraint(
        "uq_video_tasks_revision", "video_tasks", ["platform", "content_id", "part", "revision"]
    )
    op.drop_constraint("uq_video_tasks_target", "video_tasks", type_="unique")


def downgrade() -> None:
    op.create_unique_constraint(
        "uq_video_tasks_target", "video_tasks", ["platform", "content_id", "part"]
    )
    op.drop_constraint("uq_video_tasks_revision", "video_tasks", type_="unique")
    op.drop_constraint("ck_video_tasks_revision", "video_tasks", type_="check")
    op.drop_column("video_tasks", "revision")
    op.drop_column("collection_processing", "content_kind")
    op.drop_column("collection_processing", "video_task_id")
