"""Store private uploads and enforce the account storage quota."""

from __future__ import annotations

from hashlib import file_digest
from pathlib import Path
from uuid import UUID, uuid4

import anyio
from fastapi import UploadFile
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    FileTooLargeError,
    StorageQuotaExceededError,
    UnsupportedFileTypeError,
    ValidationError,
)
from app.models.contract import Contract, ContractVersion
from app.models.document import Document
from app.models.enums import DocumentStatus, FileType
from app.models.user import User
from app.repositories.document_repo import DocumentRepository
from app.services.parsing import validate_format

_CHUNK_BYTES = 64 * 1024


async def save_upload(file: UploadFile, dest: Path) -> int:
    """
    Stream `file` into `dest` and return the byte count.

    Raises FileTooLargeError once more than the configured limit has arrived,
    deleting the partial file first so a rejected upload leaves nothing behind.
    Trusting Content-Length instead would mean trusting the client about the
    size of the body it is still sending.
    """
    size = 0
    try:
        async with await anyio.open_file(dest, "wb") as out:
            while chunk := await file.read(_CHUNK_BYTES):
                size += len(chunk)
                if size > settings.max_upload_size_bytes:
                    raise FileTooLargeError(
                        f"File exceeds the {settings.max_upload_size_mb}MB upload limit."
                    )
                await out.write(chunk)
        if size == 0:
            raise ValidationError("Uploaded file is empty.")
    except BaseException:
        await anyio.Path(dest).unlink(missing_ok=True)
        raise

    return size


_FILE_TYPES = {".pdf": FileType.pdf, ".docx": FileType.docx}


def upload_dir() -> Path:
    path = settings.upload_path
    path.mkdir(parents=True, exist_ok=True)
    return path


def original_path(document_id: UUID, file_type: FileType) -> Path:
    return settings.upload_path / "documents" / f"{document_id}.{file_type.value}"


def display_filename(name: str) -> str:
    clean = "".join(c for c in name.replace(chr(92), "/").rsplit("/", 1)[-1] if c.isprintable())
    return clean.strip()[:500] or "document"


def _fingerprint(path: Path, file_type: FileType) -> str:
    validate_format(path, file_type)
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


async def lock_account_storage(db: AsyncSession, user_id: UUID) -> None:
    # A write locks this account in PostgreSQL and starts a write transaction in SQLite.
    await db.execute(update(User).where(User.id == user_id).values(id=User.id))


def _stored_file_bytes(paths: list[str]) -> int:
    total = 0
    for path in paths:
        try:
            total += Path(path).stat().st_size
        except FileNotFoundError:
            continue
    return total


async def check_storage_quota(db: AsyncSession, user_id: UUID, size: int) -> None:
    used = await DocumentRepository(db).get_user_storage_bytes(user_id)
    if used + size <= settings.user_storage_quota_bytes:
        paths = await db.scalars(
            select(ContractVersion.file_path)
            .join(Contract)
            .where(Contract.organization_id == user_id, ContractVersion.document_id.is_(None))
            .distinct()
        )
        used += await anyio.to_thread.run_sync(_stored_file_bytes, list(paths))
    if used + size > settings.user_storage_quota_bytes:
        raise StorageQuotaExceededError(
            f"Account storage quota of {settings.user_storage_quota_mb} MB exceeded."
        )


async def store_document(
    db: AsyncSession, user_id: UUID, file: UploadFile
) -> tuple[Document, bool]:
    filename = display_filename(file.filename or "")
    file_type = _FILE_TYPES.get(Path(filename).suffix.lower())
    if file_type is None:
        raise UnsupportedFileTypeError("Choose a PDF or DOCX file.")

    staged = upload_dir() / f"{uuid4()}.upload"
    saved: Path | None = None
    try:
        size = await save_upload(file, staged)
        fingerprint = await anyio.to_thread.run_sync(_fingerprint, staged, file_type)

        await lock_account_storage(db, user_id)
        duplicate = await db.scalar(
            select(Document).where(
                Document.user_id == user_id, Document.content_sha256 == fingerprint
            )
        )
        if duplicate is not None:
            path = original_path(duplicate.id, duplicate.file_type)
            requeued = False
            if (
                duplicate.status in (DocumentStatus.ready, DocumentStatus.failed)
                and not path.is_file()
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                staged.replace(path)
                saved = path
                if duplicate.status is DocumentStatus.failed:
                    duplicate.status = DocumentStatus.queued
                    duplicate.retry_count = 0
                    duplicate.error_reason = None
                    requeued = True
            await db.commit()
            return duplicate, requeued

        await check_storage_quota(db, user_id, size)
        document = await DocumentRepository(db).create(
            user_id=user_id,
            filename=filename,
            file_type=file_type,
            file_size_bytes=size,
            status=DocumentStatus.queued,
        )
        document.content_sha256 = fingerprint
        document.max_retries = settings.ingestion_max_retries
        saved = original_path(document.id, file_type)
        saved.parent.mkdir(parents=True, exist_ok=True)
        staged.replace(saved)
        await db.commit()
        return document, True
    except Exception:
        await db.rollback()
        if saved is not None:
            saved.unlink(missing_ok=True)
        raise
    finally:
        staged.unlink(missing_ok=True)
