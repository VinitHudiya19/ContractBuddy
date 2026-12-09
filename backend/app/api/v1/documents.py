from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.core.exceptions import DocumentInUseError, DocumentNotFoundError, DocumentNotReadyError
from app.db.session import get_db
from app.db.vector_store import vector_destination
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import ai_rate_limit, rate_limit
from app.models.contract import ContractVersion
from app.models.document import Document, DocumentChunk, DocumentCleanup
from app.models.enums import DocumentStatus, FileType
from app.models.user import User
from app.repositories.document_repo import DocumentRepository
from app.schemas.document import (
    DocumentPublic,
    DocumentStatusResponse,
    PassagePublic,
    ReindexRequest,
    ReindexResponse,
    SummarizeRequest,
    SummarizeResponse,
)
from app.services.recovery import finish_document_cleanup
from app.services.summarization import summarize_documents
from app.services.uploads import lock_account_storage, original_path, store_document

router = APIRouter(prefix="/api/documents", tags=["documents"])
reindex_router = APIRouter(prefix="/api", tags=["documents"])


async def _owned(db: AsyncSession, document_id: UUID, user_id: UUID) -> Document:
    document = await DocumentRepository(db).get_owned(document_id, user_id)
    if document is None:
        raise DocumentNotFoundError()
    return document


@router.post("", response_model=DocumentPublic, status_code=201, dependencies=[Depends(rate_limit)])
async def upload_document(
    file: UploadFile,
    response: Response,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Document:
    document, created = await store_document(db, user.id, file)
    if not created:
        response.status_code = 200
    return document


@router.get("", response_model=list[DocumentPublic])
async def list_documents(
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Document]:
    return await DocumentRepository(db).list_for_user(user.id, limit=limit, offset=offset)


@router.get("/{document_id}", response_model=DocumentPublic)
async def get_document(
    document_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Document:
    return await _owned(db, document_id, user.id)


@router.get("/{document_id}/status", response_model=DocumentStatusResponse)
async def get_document_status(
    document_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Document:
    return await _owned(db, document_id, user.id)


@router.get("/{document_id}/file", response_class=FileResponse)
async def download_document(
    document_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    document = await _owned(db, document_id, user.id)
    path = original_path(document.id, document.file_type)
    if not path.is_file():
        raise DocumentNotFoundError("The original file is unavailable for this upload.")
    media_type = (
        "application/pdf"
        if document.file_type is FileType.pdf
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    return FileResponse(
        path,
        media_type=media_type,
        filename=document.filename,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{document_id}/passages", response_model=list[PassagePublic])
async def list_passages(
    document_id: UUID,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    chunk_id: UUID | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[DocumentChunk]:
    document = await _owned(db, document_id, user.id)
    if document.status is not DocumentStatus.ready:
        raise DocumentNotReadyError()
    stmt = select(DocumentChunk).where(
        DocumentChunk.document_id == document_id, DocumentChunk.user_id == user.id
    )
    if chunk_id is not None:
        stmt = stmt.where(DocumentChunk.id == chunk_id)
    return list(
        (
            await db.scalars(stmt.order_by(DocumentChunk.chunk_index).limit(limit).offset(offset))
        ).all()
    )


@router.post(
    "/{document_id}/retry",
    response_model=DocumentStatusResponse,
    status_code=202,
    dependencies=[Depends(rate_limit)],
)
async def retry_document(
    document_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Document:
    document = await _owned(db, document_id, user.id)
    path = original_path(document.id, document.file_type)
    if not path.is_file() and not document.chunk_count:
        raise DocumentNotReadyError("The original file is unavailable. Upload a fresh copy.")
    result = await db.execute(
        update(Document)
        .where(Document.id == document_id, Document.status == DocumentStatus.failed)
        .values(status=DocumentStatus.queued, error_reason=None, retry_count=0)
    )
    if not result.rowcount:
        raise DocumentNotReadyError("Only failed documents can be retried.")
    await db.commit()
    return document


@router.delete("/{document_id}", response_model=None, status_code=204)
async def delete_document(
    document_id: UUID,
    background: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await lock_account_storage(db, user.id)
    document = await _owned(db, document_id, user.id)
    report = await db.scalar(
        select(ContractVersion.id).where(ContractVersion.document_id == document_id).limit(1)
    )
    if report is not None:
        raise DocumentInUseError()
    result = await db.execute(
        delete(Document).where(
            Document.id == document_id,
            Document.user_id == user.id,
            Document.status.not_in([DocumentStatus.processing, DocumentStatus.queued]),
        )
    )
    if not result.rowcount:
        raise DocumentNotReadyError("Wait for processing to finish before deleting this document.")
    db.add(
        DocumentCleanup(
            document_id=document_id,
            file_type=document.file_type.value,
            destination=document.index_destination or vector_destination(),
        )
    )
    await db.commit()
    background.add_task(finish_document_cleanup, document_id)


@router.post(
    "/{document_id}/summarize",
    response_model=SummarizeResponse,
    dependencies=[Depends(ai_rate_limit)],
)
async def summarize(
    document_id: UUID,
    body: SummarizeRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SummarizeResponse:
    ids = [document_id, *(body.extra_document_ids if body else [])]
    summary, stats = await summarize_documents(db, user_id=user.id, document_ids=ids)
    return SummarizeResponse(summary=summary, stats=stats)


@reindex_router.post("/reindex", response_model=ReindexResponse, dependencies=[Depends(rate_limit)])
async def reindex(
    body: ReindexRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ReindexResponse:
    document = await _owned(db, body.document_id, user.id)
    result = await db.execute(
        update(Document)
        .where(Document.id == document.id, Document.status == DocumentStatus.ready)
        .values(status=DocumentStatus.queued, retry_count=0)
    )
    if not result.rowcount:
        raise DocumentNotReadyError("Only ready documents can be reindexed.")
    await db.commit()
    return ReindexResponse(document_id=document.id, status=DocumentStatus.queued)
