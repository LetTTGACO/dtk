"""Pin collection subscriptions to an optional platform identity."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020_collection_identity"
down_revision = "0019_collection_transcript"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("collection_subscriptions", sa.Column("identity_id", sa.Uuid()))


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM collection_subscriptions WHERE identity_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Remove identity-bound subscriptions before downgrading';
            END IF;
        END $$
        """
    )
    op.drop_column("collection_subscriptions", "identity_id")
