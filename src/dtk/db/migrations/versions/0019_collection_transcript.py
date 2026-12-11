"""Record whether collection processing produced a transcript."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_collection_transcript"
down_revision = "0018_collection_processing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("collection_processing", sa.Column("transcription_status", sa.Text()))
    op.execute(
        """
        UPDATE collection_processing AS processing
        SET transcription_status = CASE
            WHEN transcript.text ~ '[^[:space:]]' THEN 'with_text'
            ELSE 'no_text'
        END
        FROM transcriptions AS transcript
        WHERE processing.transcription_id = transcript.id
          AND processing.ready_at IS NOT NULL
          AND transcript.state = 'done'
        """
    )


def downgrade() -> None:
    op.drop_column("collection_processing", "transcription_status")
