"""Store timed speech segments with each transcript."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0022_transcript_segments"
down_revision = "0021_sensevoice_transcripts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "transcriptions",
        sa.Column(
            "segments", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
    )
    op.create_check_constraint(
        "ck_transcriptions_segments", "transcriptions", "jsonb_typeof(segments) = 'array'"
    )


def downgrade() -> None:
    op.drop_constraint("ck_transcriptions_segments", "transcriptions", type_="check")
    op.drop_column("transcriptions", "segments")
