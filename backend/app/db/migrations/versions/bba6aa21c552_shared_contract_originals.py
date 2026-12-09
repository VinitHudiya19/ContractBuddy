"""Link new clause analysis reports to their library originals."""

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID

revision = "bba6aa21c552"
down_revision = "037ce31cf23e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("contract_versions", sa.Column("document_id", GUID(), nullable=True))
    op.create_foreign_key(
        "fk_contract_versions_document_id", "contract_versions", "documents",
        ["document_id"], ["id"],
    )
    op.create_index("ix_contract_versions_document_id", "contract_versions", ["document_id"])


def downgrade() -> None:
    linked = op.get_bind().execute(sa.text(
        "SELECT 1 FROM contract_versions WHERE document_id IS NOT NULL LIMIT 1"
    )).first()
    if linked:
        raise RuntimeError("Downgrading would break shared report originals.")
    op.drop_index("ix_contract_versions_document_id", table_name="contract_versions")
    op.drop_constraint("fk_contract_versions_document_id", "contract_versions", type_="foreignkey")
    op.drop_column("contract_versions", "document_id")
