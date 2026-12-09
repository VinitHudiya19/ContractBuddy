"""
Pydantic schemas for documents.
"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.enums import DocumentStatus, FileType


class DocumentPublic(BaseModel):
    id: UUID
    filename: str
    file_type: FileType
    file_size_bytes: int
    status: DocumentStatus
    page_count: int | None
    chunk_count: int
    retry_count: int = 0
    max_retries: int = 3
    error_reason: str | None
    uploaded_at: datetime
    has_original: bool

    model_config = {"from_attributes": True}


class PassagePublic(BaseModel):
    id: UUID
    chunk_index: int
    page_number: int | None
    section: str | None
    clause_number: str | None = None
    page_end: int | None = None
    content: str

    model_config = {"from_attributes": True}


class DocumentStatusResponse(BaseModel):
    id: UUID
    status: DocumentStatus
    retry_count: int = 0
    max_retries: int = 3
    error_reason: str | None = None


class SummarizeRequest(BaseModel):
    extra_document_ids: list[UUID] = Field(default_factory=list, max_length=10)


class SummarizeResponse(BaseModel):
    summary: str
    stats: dict


class ReindexRequest(BaseModel):
    document_id: UUID


class ReindexResponse(BaseModel):
    document_id: UUID
    status: DocumentStatus
