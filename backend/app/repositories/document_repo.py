from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document
from app.models.enums import DocumentStatus, FileType


class DocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_owned(self, document_id: UUID, user_id: UUID) -> Document | None:
        result = await self.session.execute(
            select(Document).where(Document.id == document_id, Document.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def get_user_storage_bytes(self, user_id: UUID) -> int:
        result = await self.session.execute(
            select(func.coalesce(func.sum(Document.file_size_bytes), 0)).where(
                Document.user_id == user_id
            )
        )
        return int(result.scalar_one() or 0)

    async def list_for_user(self, user_id: UUID, *, limit: int, offset: int = 0) -> list[Document]:
        result = await self.session.execute(
            select(Document)
            .where(Document.user_id == user_id)
            .order_by(Document.uploaded_at.desc(), Document.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())

    async def create(
        self,
        *,
        user_id: UUID,
        filename: str,
        file_type: FileType,
        file_size_bytes: int,
        status: DocumentStatus = DocumentStatus.queued,
    ) -> Document:
        document = Document(
            user_id=user_id,
            filename=filename,
            file_type=file_type,
            file_size_bytes=file_size_bytes,
            status=status,
        )
        self.session.add(document)
        await self.session.flush()
        return document
