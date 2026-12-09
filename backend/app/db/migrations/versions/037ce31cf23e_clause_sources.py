"""Keep clause numbers and PDF page breaks on passages."""

import sqlalchemy as sa
from alembic import op

from app.models.types import JSONBType

revision = "037ce31cf23e"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("document_chunks", sa.Column("clause_number", sa.String(64), nullable=True))
    op.add_column("document_chunks", sa.Column("page_breaks", JSONBType(), nullable=True))
    op.create_index(
        "ix_document_chunks_clause", "document_chunks", ["user_id", "document_id", "clause_number"]
    )


def downgrade() -> None:
    op.drop_index("ix_document_chunks_clause", table_name="document_chunks")
    op.drop_column("document_chunks", "page_breaks")
    op.drop_column("document_chunks", "clause_number")
