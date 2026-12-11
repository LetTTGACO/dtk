"""Move preserved video materials into the generic video task archive."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0028_video_task_archive"
down_revision = "0027_video_task_optional_text"
branch_labels = None
depends_on = None

ARCHIVES = "video_task_archives"
FRAMES = "video_task_archive_frames"


def upgrade() -> None:
    op.rename_table("video_task_originals", ARCHIVES)
    op.rename_table("video_task_original_frames", FRAMES)
    op.execute(
        "ALTER INDEX ix_video_task_original_frames_requested RENAME TO ix_video_archive_frames_requested"
    )
    op.execute(
        "ALTER INDEX ix_video_task_original_frames_actual RENAME TO ix_video_archive_frames_actual"
    )
    op.add_column(ARCHIVES, sa.Column("public_id", sa.Text()))
    op.add_column(ARCHIVES, sa.Column("transcript_data", JSONB(none_as_null=True)))

    op.execute("UPDATE video_task_archives SET public_id = replace(CAST(id AS TEXT), '-', '')")
    # Keep the original JSON bytes. Backfill the same text and millisecond intervals
    # that DTK exposed before the migration, including v1 archives with segments only.
    op.execute(
        r"""
        UPDATE video_task_archives AS archive
        SET transcript_data = jsonb_build_object(
            'text', COALESCE(source.doc -> 'text', to_jsonb(COALESCE(rendered.text, ''))),
            'segments', COALESCE(rendered.segments, '[]'::jsonb),
            'duration_ms', round((source.doc ->> 'duration')::numeric * 1000)::bigint,
            'timestamp_kind', source.doc -> 'timestamp_kind'
        )
        FROM (
            SELECT id, convert_from(transcript_json, 'UTF8')::jsonb AS doc
            FROM video_task_archives
            WHERE transcript_json IS NOT NULL
        ) AS source
        CROSS JOIN LATERAL (
            SELECT
                string_agg(segment.entry ->> 'text', E'\n' ORDER BY segment.position) AS text,
                jsonb_agg(jsonb_build_object(
                    'start_ms', round((segment.entry ->> 'start')::numeric * 1000)::bigint,
                    'end_ms', round((segment.entry ->> 'end')::numeric * 1000)::bigint,
                    'text', segment.entry -> 'text'
                ) ORDER BY segment.position) AS segments
            FROM jsonb_array_elements(source.doc -> 'segments') WITH ORDINALITY
                AS segment(entry, position)
        ) AS rendered
        WHERE archive.id = source.id
        """
    )

    op.alter_column(ARCHIVES, "public_id", nullable=False)
    op.create_check_constraint(
        "ck_video_task_archives_public_id",
        ARCHIVES,
        "public_id IN (CAST(id AS TEXT), replace(CAST(id AS TEXT), '-', ''))",
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM video_task_archives
                WHERE public_id <> replace(CAST(id AS TEXT), '-', '')
                   OR (transcript_data IS NOT NULL AND transcript_json IS NULL)
            ) THEN
                RAISE EXCEPTION 'the old schema cannot preserve the current video archives';
            END IF;
        END
        $$
        """
    )
    op.drop_constraint("ck_video_task_archives_public_id", ARCHIVES, type_="check")
    op.drop_column(ARCHIVES, "transcript_data")
    op.drop_column(ARCHIVES, "public_id")
    op.execute(
        "ALTER INDEX ix_video_archive_frames_requested RENAME TO ix_video_task_original_frames_requested"
    )
    op.execute(
        "ALTER INDEX ix_video_archive_frames_actual RENAME TO ix_video_task_original_frames_actual"
    )
    op.rename_table(FRAMES, "video_task_original_frames")
    op.rename_table(ARCHIVES, "video_task_originals")
