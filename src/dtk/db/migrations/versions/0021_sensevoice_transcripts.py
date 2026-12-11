"""Remove the independent transcript normalization step."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021_sensevoice_transcripts"
down_revision = "0020_collection_identity"
branch_labels = None
depends_on = None

TABLE = "transcriptions"
LIVE_INDEX = "ux_transcriptions_in_flight"
POLICY_CHECK = "ck_transcriptions_normalization_failure_policy"
LIVE_STATES = sa.text("state IN ('queued', 'running')")


def upgrade() -> None:
    op.drop_index(LIVE_INDEX, table_name=TABLE)
    op.drop_constraint(POLICY_CHECK, TABLE, type_="check")
    for column in (
        "normalization_requested",
        "normalization_applied",
        "normalizer",
        "normalization_failure_policy",
        "normalization_error",
    ):
        op.drop_column(TABLE, column)
    op.create_index(
        LIVE_INDEX,
        TABLE,
        ["download_id", "source_sha256", "model"],
        unique=True,
        postgresql_where=LIVE_STATES,
    )


def downgrade() -> None:
    op.drop_index(LIVE_INDEX, table_name=TABLE)
    for column in ("normalization_requested", "normalization_applied"):
        op.add_column(
            TABLE, sa.Column(column, sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    for column in ("normalizer", "normalization_failure_policy", "normalization_error"):
        op.add_column(TABLE, sa.Column(column, sa.Text()))
    op.create_check_constraint(
        POLICY_CHECK,
        TABLE,
        "normalization_failure_policy IS NULL OR normalization_failure_policy IN ('fallback','fail')",
    )
    op.create_index(
        LIVE_INDEX,
        TABLE,
        [
            "download_id",
            "source_sha256",
            "model",
            "normalization_requested",
            sa.text("COALESCE(normalizer, '')"),
            sa.text("COALESCE(normalization_failure_policy, '')"),
        ],
        unique=True,
        postgresql_where=LIVE_STATES,
    )
