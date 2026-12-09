from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DocumentNotFoundError, DocumentNotReadyError
from app.models.document import Document, DocumentChunk
from app.models.enums import DocumentStatus
from app.services.excerpts import select_excerpts


async def summarize_documents(
    session: AsyncSession, *, user_id: UUID, document_ids: list[UUID]
) -> tuple[str, dict]:
    documents = (
        await session.scalars(
            select(Document).where(Document.id.in_(document_ids), Document.user_id == user_id)
        )
    ).all()
    if len(documents) != len(set(document_ids)):
        raise DocumentNotFoundError()
    not_ready = [d for d in documents if d.status is not DocumentStatus.ready]
    if not_ready:
        raise DocumentNotReadyError(
            f"Document(s) still processing: {', '.join(d.filename for d in not_ready)}"
        )

    chunks = (
        await session.scalars(
            select(DocumentChunk)
            .where(DocumentChunk.user_id == user_id, DocumentChunk.document_id.in_(document_ids))
            .order_by(DocumentChunk.document_id, DocumentChunk.chunk_index)
        )
    ).all()
    if not chunks:
        raise DocumentNotReadyError("No content available to summarize.")

    await session.commit()
    count = min(5, len(chunks))
    selection = [
        chunks[i * (len(chunks) - 1) // (count - 1)] if count > 1 else chunks[0]
        for i in range(count)
    ]
    sources = [{"marker": f"S{i}", "text": chunk.content} for i, chunk in enumerate(selection, 1)]
    prompt = "Summarize the documents"
    excerpts = select_excerpts(prompt, sources)
    summary = ""
    if excerpts:
        quotes = [f"- “{quote}” [{marker}]" for marker, quote in excerpts]
        summary = "Passages from the contract\n\n" + "\n".join(quotes)
    return summary or "No summary passages were found.", {
        "provider": "extractive",
        "chunks": len(chunks),
        "excerpts": count,
        "batches": 1,
        "prompt_tokens": len(prompt.split()),
        "completion_tokens": len(summary.split()),
        "estimated_cost_usd": 0.0,
    }
