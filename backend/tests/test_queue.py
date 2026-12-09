"""
Indexing, recovery, and cleanup tests.
"""

import asyncio
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.document import Document, DocumentChunk
from app.models.enums import DocumentStatus, FileType
from app.models.user import User
from app.services.ingestion import process_document

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
async def sample_user_and_doc():
    from app.services.uploads import original_path

    async with AsyncSessionLocal() as session:
        user = User(
            email=f"worker_{uuid4().hex}@example.com", hashed_password="pw", full_name="Worker User"
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)

        doc = Document(
            user_id=user.id,
            filename="sample.pdf",
            file_type=FileType.pdf,
            file_size_bytes=100,
            status=DocumentStatus.queued,
        )
        session.add(doc)
        await session.commit()
        await session.refresh(doc)
        doc_id = doc.id

    # Create dummy pdf file using pymupdf
    import fitz

    pdf_path = original_path(doc_id, doc.file_type)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc_fitz = fitz.open()
    page = doc_fitz.new_page()
    sample_text = "This agreement is executed between Party A and Party B. Net 30 payment terms."
    page.insert_text((50, 50), sample_text)
    doc_fitz.save(str(pdf_path))
    doc_fitz.close()

    return doc_id, pdf_path


class TestIdempotentIngestion:
    async def test_repeated_ingestion_produces_no_duplicate_chunks(
        self, initialised_app, sample_user_and_doc
    ):
        doc_id, _ = sample_user_and_doc

        await process_document(doc_id)

        async with AsyncSessionLocal() as session:
            chunks1 = (
                (
                    await session.execute(
                        select(DocumentChunk).where(DocumentChunk.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )
            chunk_ids = {chunk.id for chunk in chunks1}
            assert chunk_ids

            doc = await session.get(Document, doc_id)
            assert doc.status == DocumentStatus.ready

        await process_document(doc_id)

        async with AsyncSessionLocal() as session:
            chunks2 = (
                (
                    await session.execute(
                        select(DocumentChunk).where(DocumentChunk.document_id == doc_id)
                    )
                )
                .scalars()
                .all()
            )

            assert {chunk.id for chunk in chunks2} == chunk_ids

            doc = await session.get(Document, doc_id)
            assert doc.status == DocumentStatus.ready


class TestWorkerRecovery:
    async def test_recovery_resets_interrupted_documents(self, initialised_app):
        async with AsyncSessionLocal() as session:
            user = User(
                email=f"recover-{uuid4().hex}@example.com",
                hashed_password="pw",
                full_name="Rec User",
            )
            session.add(user)
            await session.commit()
            await session.refresh(user)

            d_proc = Document(
                user_id=user.id,
                filename="proc.pdf",
                file_type=FileType.pdf,
                file_size_bytes=100,
                status=DocumentStatus.processing,
            )
            d_queued = Document(
                user_id=user.id,
                filename="queued.pdf",
                file_type=FileType.pdf,
                file_size_bytes=100,
                status=DocumentStatus.queued,
            )
            session.add_all([d_proc, d_queued])
            await session.commit()
            p_id, q_id = d_proc.id, d_queued.id

        assert await process_document(p_id)
        assert await process_document(q_id)

        async with AsyncSessionLocal() as session:
            d1 = await session.get(Document, p_id)
            d2 = await session.get(Document, q_id)
            assert d1.status == DocumentStatus.failed
            assert d2.status == DocumentStatus.failed
            assert "original is missing" in d1.error_reason.lower()

    async def test_interrupted_upload_resumes_from_saved_file(
        self, initialised_app, sample_user_and_doc
    ):
        document_id, _ = sample_user_and_doc
        async with AsyncSessionLocal() as session:
            document = await session.get(Document, document_id)
            document.status = DocumentStatus.processing
            await session.commit()

        assert await process_document(document_id)
        async with AsyncSessionLocal() as session:
            document = await session.get(Document, document_id)
            assert document.status == DocumentStatus.ready
            assert document.chunk_count > 0


async def test_failed_vector_delete_can_be_retried(client, user_factory, sample_pdf, monkeypatch):
    from app.core.config import settings
    from app.db.vector_store import get_vector_store
    from app.models.document import DocumentCleanup
    from app.services.recovery import finish_document_cleanup

    headers, user = await user_factory()
    response = await client.post(
        "/api/documents",
        files={"file": ("terms.pdf", sample_pdf, "application/pdf")},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    document_id = UUID(response.json()["id"])
    assert await process_document(document_id)
    store = get_vector_store()
    search = {
        "query_vector": [1.0] + [0.0] * (settings.embedding_dim - 1),
        "user_id": UUID(user["id"]),
        "document_ids": [document_id],
        "top_k": 5,
    }
    assert await store.search(**search)
    delete_vectors = store.delete_by_document
    failed_delete = AsyncMock(side_effect=RuntimeError("store unavailable"))
    monkeypatch.setattr(store, "delete_by_document", failed_delete)

    response = await client.delete(f"/api/documents/{document_id}", headers=headers)
    assert response.status_code == 204
    failed_delete.assert_awaited_once_with(document_id)
    async with AsyncSessionLocal() as session:
        assert await session.get(Document, document_id) is None
        assert await session.get(DocumentCleanup, document_id) is not None

    monkeypatch.setattr(store, "delete_by_document", delete_vectors)
    await finish_document_cleanup(document_id)
    assert await store.search(**search) == []
    async with AsyncSessionLocal() as session:
        assert await session.get(DocumentCleanup, document_id) is None


async def test_embedding_change_uses_keywords_until_reindexed(
    client, user_factory, sample_pdf, monkeypatch
):
    from app.core.config import settings
    from app.db.vector_store import get_vector_store
    from app.services.hybrid_retrieval import retrieve

    headers, user = await user_factory()
    response = await client.post(
        "/api/documents",
        files={"file": ("terms.pdf", sample_pdf, "application/pdf")},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    document_id = UUID(response.json()["id"])
    assert await process_document(document_id)
    store = get_vector_store()
    search = AsyncMock(wraps=store.search)
    monkeypatch.setattr(store, "search", search)
    monkeypatch.setattr(settings, "local_embed_revision", "test-revision")
    scope = {
        "user_id": UUID(user["id"]),
        "query": "payment invoice",
        "document_scope": [document_id],
    }

    chunks = await retrieve(**scope)
    assert any("Net 30 days" in chunk.content for chunk in chunks)
    search.assert_not_awaited()

    response = await client.post(
        "/api/reindex", headers=headers, json={"document_id": str(document_id)}
    )
    assert response.status_code == 200, response.text
    assert await process_document(document_id)
    chunks = await retrieve(**scope)
    assert chunks
    search.assert_awaited_once()


async def test_postgres_reclaims_job_after_worker_is_killed(client, user_factory, sample_pdf):
    import os
    import sys

    from app.core.config import settings

    if settings.is_sqlite:
        pytest.skip("requires PostgreSQL")

    headers, _ = await user_factory()
    response = await client.post(
        "/api/documents", headers=headers, files={"file": ("crash.pdf", sample_pdf)}
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "queued"
    document_id = UUID(response.json()["id"])

    code = """
import asyncio
import sys
from uuid import UUID
from app.db.vector_store import init_vector_store
from app.services import ingestion

async def pause(*args):
    print("claimed", flush=True)
    await asyncio.Event().wait()

async def main():
    await init_vector_store()
    ingestion._write_index = pause
    await ingestion.process_document(UUID(sys.argv[1]))

asyncio.run(main())
"""
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        code,
        str(document_id),
        stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    try:
        assert (await asyncio.wait_for(worker.stdout.readline(), 25)).strip() == b"claimed"
        assert not await process_document(document_id)
        async with AsyncSessionLocal() as session:
            document = await session.get(Document, document_id)
            assert document.status == DocumentStatus.processing
            assert document.retry_count == 1
            assert document.chunk_count > 0
    finally:
        if worker.returncode is None:
            worker.kill()
        await worker.wait()

    async with asyncio.timeout(10):
        while not await process_document(document_id):
            await asyncio.sleep(0.1)
    async with AsyncSessionLocal() as session:
        document = await session.get(Document, document_id)
        assert document.status == DocumentStatus.ready
        assert document.retry_count == 1


async def test_postgres_reindex_leaves_another_document_available_to_index(
    client, user_factory, sample_pdf, sample_user_and_doc, monkeypatch
):
    from app.core.config import settings
    from app.services import ingestion

    if settings.is_sqlite:
        pytest.skip("requires PostgreSQL")

    headers, _ = await user_factory()
    response = await client.post(
        "/api/documents", headers=headers, files={"file": ("reindex.pdf", sample_pdf)}
    )
    assert response.status_code == 201, response.text
    target = UUID(response.json()["id"])
    assert await process_document(target)
    upload_id, _ = sample_user_and_doc

    async def reindex():
        return await client.post("/api/reindex", headers=headers, json={"document_id": str(target)})

    responses = await asyncio.gather(reindex(), reindex())
    assert sorted(response.status_code for response in responses) == [200, 409]

    started = asyncio.Event()
    release = asyncio.Event()
    write_index = ingestion._write_index

    async def pause_reindex(document, chunks):
        if document.id == target:
            started.set()
            await release.wait()
        await write_index(document, chunks)

    monkeypatch.setattr(ingestion, "_write_index", pause_reindex)
    job = asyncio.create_task(process_document(target))
    try:
        await asyncio.wait_for(started.wait(), 10)
        assert not await process_document(target)
        assert await asyncio.wait_for(process_document(upload_id), 10)
        async with AsyncSessionLocal() as session:
            assert (await session.get(Document, upload_id)).status == DocumentStatus.ready
            assert (await session.get(Document, target)).status == DocumentStatus.processing
    finally:
        release.set()
        assert await asyncio.wait_for(job, 10)
