"""Add document sources and align the PostgreSQL schema with the application."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None

_CONTRACT_FIELDS: dict[str, sa.types.TypeEngine] = {
    "contract_number": sa.String(50),
    "owner": sa.String(120),
    "department": sa.String(100),
    "vendor": sa.String(150),
    "client": sa.String(150),
    "value": sa.Float(),
    "currency": sa.String(10),
    "effective_date": sa.String(30),
    "expiry_date": sa.String(30),
    "renewal_date": sa.String(30),
    "priority": sa.String(20),
    "health_score": sa.Integer(),
    "risk_score": sa.Integer(),
    "missing_clauses": sa.Text(),
    "obligations": sa.Text(),
    "payment_terms": sa.Text(),
    "parties": sa.Text(),
    "auto_tags": sa.Text(),
    "action_items": sa.Text(),
    "compliance_flags": sa.Text(),
}
_VERSION_FK = "contract_versions_contract_id_fkey"
_CONTRACT_STATUS = postgresql.ENUM("draft", "uploaded", "ai_processed", "review", "legal_approval", "finance_approval", "final_approval", "active", "expired", "archived", name="contract_status")


def upgrade() -> None:
    op.add_column("documents", sa.Column("content_sha256", sa.String(64), nullable=True))
    op.add_column("document_chunks", sa.Column("section", sa.String(200), nullable=True))

    op.create_index("ix_documents_owner_fingerprint", "documents", ["user_id", "content_sha256"], unique=True)
    op.create_index("ix_document_chunks_order", "document_chunks", ["document_id", "chunk_index"])

    for name, column_type in _CONTRACT_FIELDS.items():
        op.add_column("contracts", sa.Column(name, column_type, nullable=True))

    if op.get_bind().dialect.name == "postgresql":
        op.alter_column(
            "conversations", "document_scope", type_=postgresql.ARRAY(postgresql.UUID()),
            postgresql_using="translate(document_scope, '[]\"', '{}')::uuid[]",
        )
        op.alter_column("messages", "citations", type_=postgresql.JSONB(), postgresql_using="citations::jsonb")
        op.drop_constraint(_VERSION_FK, "contract_versions", type_="foreignkey")
        for table, column in (("contracts", "id"), ("contracts", "organization_id"),
                              ("contract_versions", "id"), ("contract_versions", "contract_id")):
            op.alter_column(table, column, type_=postgresql.UUID(), postgresql_using=f"{column}::uuid")
        op.create_foreign_key(
            _VERSION_FK, "contract_versions", "contracts", ["contract_id"], ["id"], ondelete="CASCADE"
        )
        op.create_foreign_key(
            "contracts_owner_fkey", "contracts", "users", ["organization_id"], ["id"],
            ondelete="CASCADE", postgresql_not_valid=True,
        )
        _CONTRACT_STATUS.create(op.get_bind(), checkfirst=False)
        op.alter_column("contracts", "status", server_default=None)
        op.alter_column("contracts", "status", type_=_CONTRACT_STATUS, postgresql_using="status::contract_status")
        op.alter_column("contracts", "status", server_default="draft")
        for table, column in (("contracts", "created_at"), ("contracts", "updated_at"),
                              ("contract_versions", "created_at")):
            op.alter_column(table, column, type_=sa.DateTime(timezone=True),
                            postgresql_using=f"{column} AT TIME ZONE 'UTC'")
    op.create_index("ix_contracts_organization_id", "contracts", ["organization_id"])
    op.create_index("ix_contract_versions_contract_id", "contract_versions", ["contract_id"])


def downgrade() -> None:
    op.drop_index("ix_contract_versions_contract_id", table_name="contract_versions")
    op.drop_index("ix_contracts_organization_id", table_name="contracts")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint("contracts_owner_fkey", "contracts", type_="foreignkey")
        op.drop_constraint(_VERSION_FK, "contract_versions", type_="foreignkey")
        for table, column in (("contracts", "id"), ("contracts", "organization_id"),
                              ("contract_versions", "id"), ("contract_versions", "contract_id")):
            op.alter_column(table, column, type_=sa.String(36), postgresql_using=f"{column}::text")
        op.create_foreign_key(
            _VERSION_FK, "contract_versions", "contracts", ["contract_id"], ["id"], ondelete="CASCADE"
        )
        op.alter_column("contracts", "status", server_default=None)
        op.alter_column("contracts", "status", type_=sa.String(20), postgresql_using="status::text")
        op.alter_column("contracts", "status", server_default="draft")
        _CONTRACT_STATUS.drop(op.get_bind(), checkfirst=False)
        for table, column in (("contracts", "created_at"), ("contracts", "updated_at"),
                              ("contract_versions", "created_at")):
            op.alter_column(table, column, type_=sa.DateTime(),
                            postgresql_using=f"{column} AT TIME ZONE 'UTC'")
        op.alter_column(
            "conversations", "document_scope", type_=sa.Text(),
            postgresql_using="to_json(document_scope)::text",
        )
        op.alter_column("messages", "citations", type_=sa.Text(), postgresql_using="citations::text")
    for name in reversed(_CONTRACT_FIELDS):
        op.drop_column("contracts", name)
    op.drop_index("ix_document_chunks_order", table_name="document_chunks")
    op.drop_index("ix_documents_owner_fingerprint", table_name="documents")
    op.drop_column("document_chunks", "section")
    op.drop_column("documents", "content_sha256")
