"""Keep public video task IDs independently from queue retention."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023_video_tasks"
down_revision = "0022_transcript_segments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "video_tasks",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("content_id", sa.Text(), nullable=False),
        sa.Column("part", sa.Integer(), nullable=False),
        sa.Column("download_id", sa.Uuid()),
        sa.Column("transcription_id", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("platform", "content_id", "part", name="uq_video_tasks_target"),
        sa.CheckConstraint("part >= 1", name="ck_video_tasks_part"),
    )


def downgrade() -> None:
    op.drop_table("video_tasks")
