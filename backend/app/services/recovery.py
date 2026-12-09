import asyncio
from time import time
from uuid import UUID

from sqlalchemy import delete, func, select, update

from app.core.logging import get_logger
from app.db.session import AsyncSessionLocal
from app.db.vector_store import get_vector_store, vector_destination
from app.models.document import DocumentCleanup
from app.models.enums import FileType
from app.services.uploads import original_path, upload_dir

logger = get_logger(__name__)


def sweep_staging_dir() -> int:
    removed = 0
    cutoff = time() - 24 * 60 * 60
    for leftover in upload_dir().glob("*.upload"):
        try:
            UUID(leftover.stem)
            if leftover.stat().st_mtime >= cutoff:
                continue
            leftover.unlink()
        except (ValueError, OSError):
            continue
        removed += 1
    return removed


async def finish_document_cleanup(document_id: UUID) -> None:
    async with AsyncSessionLocal() as session:
        job = await session.get(DocumentCleanup, document_id)
    if job is None:
        return

    try:
        original_path(document_id, FileType(job.file_type)).unlink(missing_ok=True)
        if job.destination != vector_destination():
            return
        await get_vector_store().delete_by_document(document_id)
    except Exception as exc:
        logger.warning(
            "document cleanup deferred",
            extra={
                "document_id": str(document_id),
                "error_type": type(exc).__name__,
            },
        )
        async with AsyncSessionLocal() as session:
            await session.execute(
                update(DocumentCleanup)
                .where(DocumentCleanup.document_id == document_id)
                .values(queued_at=func.now())
            )
            await session.commit()
        return

    async with AsyncSessionLocal() as session:
        await session.execute(
            delete(DocumentCleanup).where(DocumentCleanup.document_id == document_id)
        )
        await session.commit()


async def retry_document_cleanup() -> None:
    while True:
        try:
            async with AsyncSessionLocal() as session:
                ids = list(
                    await session.scalars(
                        select(DocumentCleanup.document_id)
                        .where(DocumentCleanup.destination == vector_destination())
                        .order_by(DocumentCleanup.queued_at, DocumentCleanup.document_id)
                        .limit(25)
                    )
                )
            for document_id in ids:
                await finish_document_cleanup(document_id)
        except Exception as exc:
            logger.warning("cleanup pass failed", extra={"error_type": type(exc).__name__})
        await asyncio.sleep(30)
