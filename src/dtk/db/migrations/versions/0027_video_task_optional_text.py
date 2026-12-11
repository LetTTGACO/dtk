"""Allow archived tasks whose original output did not include a transcript."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0027_video_task_optional_text"
down_revision = "0026_video_task_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("video_task_originals", "transcript_json", nullable=True)
    op.add_column(
        "video_task_originals",
        sa.Column("original_status", sa.Text(), nullable=False, server_default="completed"),
    )


def downgrade() -> None:
    op.alter_column("video_task_originals", "transcript_json", nullable=False)
    op.drop_column("video_task_originals", "original_status")
