"""
Database repository for conversations and messages.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConversationNotFoundError
from app.models.conversation import Conversation, Message
from app.models.enums import MessageRole


class ConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def require_owned(self, conversation_id: UUID, user_id: UUID) -> Conversation:
        conversation = await self.session.scalar(
            select(Conversation).where(
                Conversation.id == conversation_id, Conversation.user_id == user_id
            )
        )
        if conversation is None:
            raise ConversationNotFoundError()
        return conversation

    async def list_for_user(
        self, user_id: UUID, *, limit: int, offset: int = 0
    ) -> list[Conversation]:
        result = await self.session.execute(
            select(Conversation)
            .where(Conversation.user_id == user_id)
            # id breaks ties so a row can't shift between pages and get served
            # twice (or skipped) when timestamps collide.
            .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())

    async def create(
        self,
        *,
        user_id: UUID,
        title: str | None = None,
        document_scope: list[UUID] | None = None,
    ) -> Conversation:
        conversation = Conversation(
            user_id=user_id,
            title=title or "New conversation",
            document_scope=document_scope,
        )
        self.session.add(conversation)
        await self.session.flush()
        return conversation

    async def get_messages(self, conversation_id: UUID) -> list[Message]:
        result = await self.session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(
                Message.created_at,
                case((Message.role == MessageRole.user, 0), else_=1),
                Message.id,
            )
        )
        return list(result.scalars().all())

    async def add_exchange(
        self,
        *,
        conversation: Conversation,
        question: str,
        answer: str,
        citations: list[dict],
    ) -> Message:
        asked_at = datetime.now(UTC)
        question_message = Message(
            conversation_id=conversation.id,
            role=MessageRole.user,
            content=question,
            created_at=asked_at,
        )
        message = Message(
            conversation_id=conversation.id,
            role=MessageRole.assistant,
            content=answer,
            citations=citations,
            created_at=asked_at + timedelta(microseconds=1),
        )
        self.session.add_all([question_message, message])
        if conversation.title == "New conversation":
            conversation.title = question[:80] + ("..." if len(question) > 80 else "")
        conversation.updated_at = message.created_at
        await self.session.flush()
        return message
