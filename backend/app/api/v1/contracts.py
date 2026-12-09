"""
Contract endpoints.

Upload a contract, get structured analysis back (parties, obligations, missing
clauses, risk/health scores), list them, and re-run the analysis on demand.
Every query is scoped to the calling user. A contract id from another account
returns 404, not someone else's data.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

from anyio import to_thread
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.core.config import settings
from app.core.exceptions import (
    DocumentNotFoundError,
    NotFoundError,
    UnsupportedFileTypeError,
    ValidationError,
)
from app.core.logging import get_logger
from app.db.session import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import ai_rate_limit
from app.models.contract import Contract, ContractVersion
from app.models.document import Document
from app.models.enums import FileType
from app.models.user import User
from app.repositories.contract_repo import ContractRepository
from app.repositories.document_repo import DocumentRepository
from app.schemas.contract import ContractResponse
from app.services.contract_analysis import analyze_contract
from app.services.parsing import parse_document
from app.services.uploads import (
    check_storage_quota,
    display_filename,
    lock_account_storage,
    original_path,
    save_upload,
    store_document,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api/contracts", tags=["contracts"])

_SUPPORTED = {".pdf", ".docx", ".txt", ".md"}


def _contract_dir() -> Path:
    path = settings.upload_path / "contracts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix in {".pdf", ".docx"}:
            blocks, _ = parse_document(path, FileType(suffix[1:]))
            return "\n".join(block.text for block in blocks)
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise NotFoundError("The original contract file is unavailable.") from exc
    except UnicodeError as exc:
        raise ValidationError("Text contracts must use UTF-8.") from exc
    if "\x00" in text or not text.strip():
        raise ValidationError("The contract file has no readable text.")
    return text


@router.post(
    "",
    response_model=ContractResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(ai_rate_limit)],
)
@router.post(
    "/",
    response_model=ContractResponse,
    status_code=status.HTTP_201_CREATED,
    include_in_schema=False,
    dependencies=[Depends(ai_rate_limit)],
)
async def create_contract(
    title: str = Form(..., max_length=200),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ContractResponse:
    """Store a contract file and run structured analysis over its text."""
    title = title.strip()
    if not title:
        raise ValidationError("Contract title is required.")

    filename = display_filename(file.filename or "")
    suffix = Path(filename).suffix.lower()
    if suffix not in _SUPPORTED:
        raise UnsupportedFileTypeError(
            f"Supported contract formats: {', '.join(sorted(_SUPPORTED))}."
        )

    document_id = None
    size = 0
    owns_file = suffix in {".txt", ".md"}
    if owns_file:
        path = _contract_dir() / f"{uuid4()}{suffix}"
    else:
        document, _ = await store_document(db, user.id, file)
        document_id = document.id
        path = original_path(document.id, document.file_type)

    try:
        if owns_file:
            size = await save_upload(file, path)
            await check_storage_quota(db, user.id, size)
            await db.commit()
        text = await to_thread.run_sync(extract_text, path)
        analysis = await analyze_contract(title, text)

        await lock_account_storage(db, user.id)
        if document_id is None:
            await check_storage_quota(db, user.id, size)
        elif await db.scalar(
            select(Document.id).where(Document.id == document_id, Document.user_id == user.id)
        ) is None:
            raise DocumentNotFoundError()
        contract = ContractRepository(db).create_contract(
            title=title,
            filename=filename[:255],
            organization_id=user.id,
            file_path=str(path),
            document_id=document_id,
            analysis=analysis,
        )
        await db.commit()
    except BaseException:
        if owns_file:
            path.unlink(missing_ok=True)
        raise
    await db.refresh(contract)

    logger.info(
        "contract analysed",
        extra={
            "contract_id": str(contract.id),
            "source": analysis.get("analysis_source"),
            "chars": len(text),
        },
    )
    return ContractResponse.model_validate(contract)


@router.get("", response_model=list[ContractResponse])
@router.get("/", response_model=list[ContractResponse], include_in_schema=False)
async def list_contracts(
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[ContractResponse]:
    """Every contract belonging to the current user, newest first."""
    result = await db.execute(
        select(Contract)
        .where(Contract.organization_id == user.id)
        .order_by(Contract.created_at.desc(), Contract.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [ContractResponse.model_validate(c) for c in result.scalars().all()]


@router.get("/{contract_id}", response_model=ContractResponse)
async def get_contract(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ContractResponse:
    contract = await _get_owned(db, contract_id, user)
    return ContractResponse.model_validate(contract)


@router.delete("/{contract_id}", status_code=204, response_model=None)
async def delete_contract(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> None:
    contract = await _get_owned(db, contract_id, user)

    paths = await db.scalars(
        select(ContractVersion.file_path).where(
            ContractVersion.contract_id == contract.id, ContractVersion.document_id.is_(None)
        )
    )
    await db.delete(contract)
    await db.commit()

    for path in paths:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "could not delete contract file",
                extra={"contract_id": str(contract.id), "error_type": type(exc).__name__},
            )


@router.post(
    "/{contract_id}/analyze",
    response_model=ContractResponse,
    dependencies=[Depends(ai_rate_limit)],
)
async def reanalyze_contract(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ContractResponse:
    """
    Re-run analysis against the stored file. Useful after adding an API key,
    since the first pass may have used the rule-based fallback.
    """
    contract = await _get_owned(db, contract_id, user)

    version = await db.scalar(
        select(ContractVersion)
        .where(ContractVersion.contract_id == contract.id)
        .order_by(ContractVersion.created_at.desc())
        .limit(1)
    )
    if version is None:
        raise NotFoundError("The original contract file is unavailable.")
    path = Path(version.file_path)
    if version.document_id is not None:
        document = await DocumentRepository(db).get_owned(version.document_id, user.id)
        if document is None:
            raise NotFoundError("The original contract file is unavailable.")
        path = original_path(document.id, document.file_type)
    text = await to_thread.run_sync(extract_text, path)

    analysis = await analyze_contract(contract.title, text)
    repo = ContractRepository(db)
    updated = await repo.update_analysis(contract, analysis)
    return ContractResponse.model_validate(updated)


async def _get_owned(db: AsyncSession, contract_id: UUID, user: User) -> Contract:
    contract = await db.scalar(
        select(Contract).where(Contract.id == contract_id, Contract.organization_id == user.id)
    )
    if contract is None:
        raise NotFoundError("Contract not found.")
    return contract
