"""
Pydantic schemas for conversations and messages.
"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.models.enums import MessageRole


class ConversationCreate(BaseModel):
    document_scope: list[UUID] | None = Field(default=None, max_length=50)
    title: str | None = Field(default=None, max_length=200)


class ConversationUpdate(BaseModel):
    """
    Partial update. `document_scope: []` and `null` both mean "search
    everything", so the UI can clear a filter without deleting the chat.
    """

    document_scope: list[UUID] | None = Field(default=None, max_length=50)
    title: str | None = Field(default=None, min_length=1, max_length=200)


class ConversationPublic(BaseModel):
    id: UUID
    title: str
    document_scope: list[UUID] | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CitationPublic(BaseModel):
    marker: str
    document_id: str
    filename: str
    page: int | None
    snippet: str
    chunk_id: str | None = None
    section: str | None = None
    clause_number: str | None = None
    page_end: int | None = None


class MessagePublic(BaseModel):
    id: UUID
    role: MessageRole
    content: str
    citations: list[CitationPublic] | None
    created_at: datetime

    model_config = {"from_attributes": True}


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    stream: bool = True

    @field_validator("question")
    @classmethod
    def validate_question(cls, v: str) -> str:
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Question cannot be empty or whitespace only.")
        return trimmed


class AskResponse(BaseModel):
    message: MessagePublic
