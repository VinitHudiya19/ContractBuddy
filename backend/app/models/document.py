"""
ORM models for Documents and Chunks.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base
from app.models.enums import DocumentStatus, FileType
from app.models.types import GUID, JSONBType, new_uuid

if TYPE_CHECKING:
    from app.models.user import User


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_owner_fingerprint", "user_id", "content_sha256", unique=True),
    )

    id: Mapped[UUID] = mapped_column(GUID(), primary_key=True, default=new_uuid)
    user_id: Mapped[UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    filename: Mapped[str] = mapped_column(String(500), nullable=False)
    file_type: Mapped[FileType] = mapped_column(Enum(FileType, name="file_type"), nullable=False)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[DocumentStatus] = mapped_column(
        Enum(DocumentStatus, name="document_status"),
        default=DocumentStatus.queued,
        nullable=False,
        index=True,
    )
    index_destination: Mapped[str | None] = mapped_column(String(64), nullable=True)
    index_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    max_retries: Mapped[int] = mapped_column(Integer, default=3, server_default="3", nullable=False)
    error_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="documents")
    chunks: Mapped[list[DocumentChunk]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )

    @property
    def has_original(self) -> bool:
        return self.content_sha256 is not None


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        Index("ix_document_chunks_order", "document_id", "chunk_index"),
        Index("ix_document_chunks_clause", "user_id", "document_id", "clause_number"),
    )

    id: Mapped[UUID] = mapped_column(GUID(), primary_key=True, default=new_uuid)
    document_id: Mapped[UUID] = mapped_column(
        GUID(), ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section: Mapped[str | None] = mapped_column(String(200), nullable=True)
    clause_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    page_breaks: Mapped[list[list[int]] | None] = mapped_column(JSONBType(), nullable=True)
    qdrant_point_id: Mapped[UUID] = mapped_column(GUID(), nullable=False, default=new_uuid)

    document: Mapped[Document] = relationship(back_populates="chunks")

    @property
    def page_end(self) -> int | None:
        return self.page_breaks[-1][1] if self.page_breaks else None


class ChunkVector(Base):
    """
    Embeddings for the built-in SQL vector store (used when Qdrant is not
    running). The Qdrant backend never touches this table.

    Vectors are stored as raw little-endian float32 so a whole result set can be
    read into one NumPy matrix with a single `frombuffer` call.
    """

    __tablename__ = "chunk_vectors"

    point_id: Mapped[UUID] = mapped_column(GUID(), primary_key=True)
    chunk_id: Mapped[UUID] = mapped_column(GUID(), index=True, nullable=False)
    user_id: Mapped[UUID] = mapped_column(GUID(), index=True, nullable=False)
    document_id: Mapped[UUID] = mapped_column(GUID(), index=True, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_preview: Mapped[str] = mapped_column(Text, default="", nullable=False)
    vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class DocumentCleanup(Base):
    __tablename__ = "document_cleanup"

    document_id: Mapped[UUID] = mapped_column(GUID(), primary_key=True)
    file_type: Mapped[str] = mapped_column(String(10), nullable=False)
    destination: Mapped[str] = mapped_column(String(64), nullable=False)
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
