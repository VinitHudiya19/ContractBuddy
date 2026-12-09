import asyncio
from uuid import UUID, uuid5

from sqlalchemy import delete, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import settings
from app.core.exceptions import UnsupportedFileTypeError, ValidationError
from app.core.logging import get_logger
from app.db.session import AsyncSessionLocal, engine
from app.db.vector_store import get_vector_store, index_signature, vector_destination
from app.models.document import Document, DocumentChunk
from app.models.enums import DocumentStatus
from app.providers.factory import get_embedder
from app.services.chunking import chunk_blocks, chunk_signature
from app.services.parsing import parse_document
from app.services.uploads import original_path

logger = get_logger(__name__)
_EMBED_BATCH = 64
_sqlite_worker = asyncio.Lock()
_PENDING = (DocumentStatus.queued, DocumentStatus.processing)
_MISSING_SOURCE = "Processing was interrupted and the original is missing. Upload a fresh copy."
_INDEX_FAILED = "Indexing could not finish. Try again from the document library."


async def _write_index(document: Document, chunks: list[DocumentChunk]) -> None:
    store = get_vector_store()
    await store.delete_by_document(document.id)
    embedder = get_embedder()
    for start in range(0, len(chunks), _EMBED_BATCH):
        batch = chunks[start : start + _EMBED_BATCH]
        vectors = await embedder.embed([chunk.content for chunk in batch])
        if any(len(vector) != settings.embedding_dim for vector in vectors):
            raise ValueError("Embedding provider returned an unexpected vector size.")
        await store.upsert(
            [
                {
                    "id": str(chunk.qdrant_point_id),
                    "vector": vector,
                    "payload": {
                        "user_id": str(document.user_id),
                        "document_id": str(document.id),
                        "chunk_id": str(chunk.id),
                        "chunk_index": chunk.chunk_index,
                        "page_number": chunk.page_number,
                        "section": chunk.section,
                        "clause_number": chunk.clause_number,
                        "page_end": chunk.page_end,
                    },
                }
                for chunk, vector in zip(batch, vectors, strict=True)
            ]
        )


async def _index_document(document_id: UUID, lock: AsyncConnection | None) -> bool:
    async with AsyncSessionLocal() as session:
        document = await session.get(Document, document_id)
        if document is None or document.status not in _PENDING:
            return False

        path = original_path(document.id, document.file_type)
        use_original = path.is_file() and (
            not document.chunk_count or document.chunk_signature != chunk_signature()
        )
        if document.retry_count >= document.max_retries or (
            not use_original and not document.chunk_count
        ):
            document.status = DocumentStatus.failed
            document.error_reason = (
                _INDEX_FAILED if document.retry_count >= document.max_retries else _MISSING_SOURCE
            )
            await session.commit()
            return True

        document.status = DocumentStatus.processing
        document.error_reason = None
        first_attempt = document.retry_count + 1
        document.retry_count = first_attempt
        await session.commit()
        try:
            if not use_original:
                chunks = list(
                    (
                        await session.scalars(
                            select(DocumentChunk)
                            .where(DocumentChunk.document_id == document_id)
                            .order_by(DocumentChunk.chunk_index)
                        )
                    ).all()
                )
                page_count = document.page_count
                if not chunks:
                    raise ValidationError("There are no saved passages to reindex.")
            else:
                blocks, page_count = await asyncio.to_thread(
                    parse_document, path, document.file_type
                )
                signature = chunk_signature()
                chunks = [
                    DocumentChunk(
                        id=uuid5(document.id, f"chunk:{signature}:{chunk.index}"),
                        qdrant_point_id=uuid5(document.id, f"vector:{signature}:{chunk.index}"),
                        document_id=document.id,
                        user_id=document.user_id,
                        chunk_index=chunk.index,
                        content=chunk.content,
                        token_count=chunk.token_count,
                        page_number=chunk.page_number,
                        section=chunk.section,
                        clause_number=chunk.clause_number,
                        page_breaks=chunk.page_breaks,
                    )
                    for chunk in chunk_blocks(blocks)
                ]
                if not chunks:
                    raise ValidationError("The document has no passages to index.")
                await session.execute(
                    delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
                )
                session.add_all(chunks)
                document.chunk_signature = signature
            document.page_count = page_count
            document.chunk_count = len(chunks)
            document.index_destination = vector_destination()
            await session.commit()
        except (ValidationError, UnsupportedFileTypeError) as exc:
            await session.rollback()
            document = await session.get(Document, document_id)
            if document is not None:
                document.status = DocumentStatus.failed
                document.error_reason = exc.message
                await session.commit()
            return True

        for attempt in range(first_attempt, document.max_retries + 1):
            if attempt != first_attempt:
                document.retry_count = attempt
                await session.commit()
            if lock is not None:
                await lock.execute(text("SELECT 1"))
            try:
                await _write_index(document, chunks)
            except Exception as exc:
                logger.warning(
                    "index write failed",
                    extra={
                        "document_id": str(document_id),
                        "attempt": attempt,
                        "error_type": type(exc).__name__,
                    },
                )
                if attempt == document.max_retries:
                    document.status = DocumentStatus.failed
                    document.error_reason = _INDEX_FAILED
                    await session.commit()
                    return True
                await asyncio.sleep(min(2 ** (attempt - 1), 10))
            else:
                if lock is not None:
                    await lock.execute(text("SELECT 1"))
                document.retry_count = attempt - 1
                document.index_signature = index_signature()
                document.status = DocumentStatus.ready
                document.error_reason = None
                await session.commit()
                return True
        return False


async def process_document(document_id: UUID) -> bool:
    if settings.is_sqlite:
        async with _sqlite_worker:
            return await _index_document(document_id, None)

    # A separate transaction holds the claim across commits on the indexing session.
    # PostgreSQL releases the lock when this connection closes.
    key = int.from_bytes(document_id.bytes[:8], "big", signed=True)
    async with engine.begin() as lock:
        claimed = await lock.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key})
        if not claimed:
            return False
        return await _index_document(document_id, lock)


async def _process_next_document() -> bool:
    query = (
        select(Document.uploaded_at, Document.id)
        .where(Document.status.in_(_PENDING))
        .order_by(Document.uploaded_at, Document.id)
        .limit(32)
    )
    page = query
    while True:
        async with AsyncSessionLocal() as session:
            candidates = (await session.execute(page)).tuples().all()
        for _, document_id in candidates:
            try:
                if await process_document(document_id):
                    return True
            except Exception as exc:
                logger.error(
                    "ingestion job interrupted",
                    extra={"document_id": str(document_id), "error_type": type(exc).__name__},
                )
        if len(candidates) < 32:
            return False
        uploaded_at, document_id = candidates[-1]
        page = query.where(tuple_(Document.uploaded_at, Document.id) > (uploaded_at, document_id))


async def run_ingestion_worker() -> None:
    while True:
        try:
            if await _process_next_document():
                continue
        except Exception as exc:
            logger.warning("ingestion poll failed", extra={"error_type": type(exc).__name__})
        await asyncio.sleep(1)
