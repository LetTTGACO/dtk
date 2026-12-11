"""Preserve imported originals and record explicit retranscription parents."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0025_video_task_originals"
down_revision = "0024_collection_video_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("video_tasks", sa.Column("previous_task_id", sa.Uuid()))
    op.create_index("ix_video_tasks_previous", "video_tasks", ["previous_task_id"])
    op.create_table(
        "video_task_originals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("platform", sa.Text()),
        sa.Column("content_id", sa.Text()),
        sa.Column("part", sa.Integer()),
        sa.Column("source_url", sa.Text()),
        sa.Column("transcript_json", sa.LargeBinary(), nullable=False),
        sa.Column("snapshot_sha256", sa.Text(), nullable=False),
        sa.Column("original_download_id", sa.Uuid()),
        sa.Column(
            "download_id", sa.Uuid(), sa.ForeignKey("media_downloads.id", ondelete="SET NULL")
        ),
    )
    op.create_table(
        "video_task_original_frames",
        sa.Column(
            "task_id",
            sa.Uuid(),
            sa.ForeignKey("video_task_originals.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("requested_ms", sa.BigInteger(), nullable=False),
        sa.Column("actual_ms", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("jpeg", sa.LargeBinary(), nullable=False),
    )
    op.create_index(
        "ix_video_task_original_frames_requested",
        "video_task_original_frames",
        ["task_id", "requested_ms"],
    )
    op.create_index(
        "ix_video_task_original_frames_actual",
        "video_task_original_frames",
        ["task_id", "actual_ms"],
    )


def downgrade() -> None:
    op.drop_table("video_task_original_frames")
    op.drop_table("video_task_originals")
    op.drop_index("ix_video_tasks_previous", table_name="video_tasks")
    op.drop_column("video_tasks", "previous_task_id")
