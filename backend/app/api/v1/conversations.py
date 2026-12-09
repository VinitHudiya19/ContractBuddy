"""
Conversation and message chat endpoints.
"""

from __future__ import annotations

import json
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.api.v1.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.core.exceptions import AppError, DocumentNotFoundError
from app.core.logging import get_logger
from app.db.session import AsyncSessionLocal, get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import ai_rate_limit
from app.models.conversation import Conversation
from app.models.document import Document
from app.models.user import User
from app.repositories.conversation_repo import ConversationRepository
from app.schemas.conversation import (
    AskRequest,
    AskResponse,
    ConversationCreate,
    ConversationPublic,
    ConversationUpdate,
    MessagePublic,
)
from app.services.generation import answer_question
from app.services.hybrid_retrieval import RetrievedChunk, retrieve

logger = get_logger(__name__)

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


async def _validate_scope(
    db: AsyncSession, user_id: UUID, scope: list[UUID] | None
) -> list[UUID] | None:
    if not scope:
        return None
    ids = list(dict.fromkeys(scope))
    owned = await db.scalars(
        select(Document.id).where(Document.user_id == user_id, Document.id.in_(ids))
    )
    if set(owned) != set(ids):
        raise DocumentNotFoundError()
    return ids


@router.post("", response_model=ConversationPublic, status_code=201)
async def create_conversation(
    body: ConversationCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationPublic:
    repo = ConversationRepository(db)
    conversation = await repo.create(
        user_id=user.id,
        title=body.title,
        document_scope=await _validate_scope(db, user.id, body.document_scope),
    )
    await db.commit()
    return ConversationPublic.model_validate(conversation)


@router.get("", response_model=list[ConversationPublic])
async def list_conversations(
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Conversation]:
    repo = ConversationRepository(db)
    return await repo.list_for_user(user.id, limit=limit, offset=offset)


@router.patch("/{conversation_id}", response_model=ConversationPublic)
async def update_conversation(
    conversation_id: UUID,
    body: ConversationUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationPublic:
    """Rename a conversation or change which documents it searches."""
    repo = ConversationRepository(db)
    conversation = await repo.require_owned(conversation_id, user.id)

    fields = body.model_dump(exclude_unset=True)
    if "title" in fields and fields["title"]:
        conversation.title = fields["title"]
    if "document_scope" in fields:
        # An empty list means "no filter", stored as NULL.
        conversation.document_scope = await _validate_scope(db, user.id, body.document_scope)

    await db.commit()
    await db.refresh(conversation)
    return ConversationPublic.model_validate(conversation)


@router.get("/{conversation_id}/messages", response_model=list[MessagePublic])
async def get_messages(
    conversation_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MessagePublic]:
    repo = ConversationRepository(db)
    await repo.require_owned(conversation_id, user.id)
    messages = await repo.get_messages(conversation_id)
    return [MessagePublic.model_validate(m) for m in messages]


@router.delete("/{conversation_id}", response_model=None, status_code=204)
async def delete_conversation(
    conversation_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    repo = ConversationRepository(db)
    conversation = await repo.require_owned(conversation_id, user.id)
    await db.delete(conversation)
    await db.commit()


@router.post(
    "/{conversation_id}/messages", response_model=AskResponse, dependencies=[Depends(ai_rate_limit)]
)
async def ask(
    conversation_id: UUID,
    body: AskRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response | AskResponse:
    repo = ConversationRepository(db)
    conversation = await repo.require_owned(conversation_id, user.id)

    user_id = user.id
    scope = conversation.document_scope
    await db.commit()
    chunks = await retrieve(user_id=user_id, query=body.question, document_scope=scope)

    if body.stream:
        return EventSourceResponse(
            _stream_answer(conversation_id, user_id, body.question, chunks),
            media_type="text/event-stream",
        )
    answer, citations = await answer_question(body.question, chunks)
    message = await _save_exchange(db, conversation_id, user_id, body.question, answer, citations)
    return AskResponse(message=message)


async def _save_exchange(
    db: AsyncSession,
    conversation_id: UUID,
    user_id: UUID,
    question: str,
    answer: str,
    citations: list[dict],
) -> MessagePublic:
    repo = ConversationRepository(db)
    conversation = await repo.require_owned(conversation_id, user_id)
    message = await repo.add_exchange(
        conversation=conversation, question=question, answer=answer, citations=citations
    )
    await db.commit()
    return MessagePublic.model_validate(message)


async def _stream_answer(
    conversation_id: UUID, user_id: UUID, question: str, chunks: list[RetrievedChunk]
):
    yield {"event": "meta", "data": json.dumps({"citations": []})}
    try:
        answer, citations = await answer_question(question, chunks)
        async with AsyncSessionLocal() as db:
            message = await _save_exchange(
                db, conversation_id, user_id, question, answer, citations
            )
    except Exception as exc:
        logger.warning("answer request failed", extra={"error_type": type(exc).__name__})
        yield {
            "event": "error",
            "data": json.dumps(
                {
                    "code": exc.code if isinstance(exc, AppError) else "ANSWER_FAILED",
                    "message": exc.message
                    if isinstance(exc, AppError)
                    else "The answer could not be saved. Please retry.",
                }
            ),
        }
        return
    yield {"event": "token", "data": json.dumps({"t": answer})}
    yield {
        "event": "done",
        "data": json.dumps(
            {
                "message_id": str(message.id),
                "citations": citations,
            }
        ),
    }
