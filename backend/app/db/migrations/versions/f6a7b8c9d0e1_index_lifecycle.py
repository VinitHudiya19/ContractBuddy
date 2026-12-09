"""Track index compatibility and persist deletion work."""

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID

revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("index_destination", sa.String(64), nullable=True))
    op.add_column("documents", sa.Column("index_signature", sa.String(64), nullable=True))
    op.add_column("documents", sa.Column("chunk_signature", sa.String(64), nullable=True))
    op.create_table(
        "document_cleanup",
        sa.Column("document_id", GUID(), primary_key=True),
        sa.Column("file_type", sa.String(10), nullable=False),
        sa.Column("destination", sa.String(64), nullable=False),
        sa.Column(
            "queued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("document_cleanup")
    op.drop_column("documents", "chunk_signature")
    op.drop_column("documents", "index_signature")
    op.drop_column("documents", "index_destination")
