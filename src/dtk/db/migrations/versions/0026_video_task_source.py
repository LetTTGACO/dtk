"""Keep the original source fingerprint if the download is removed."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0026_video_task_source"
down_revision = "0025_video_task_originals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("video_task_originals", sa.Column("retained_source_sha256", sa.Text()))


def downgrade() -> None:
    op.drop_column("video_task_originals", "retained_source_sha256")
