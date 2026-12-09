"""
End-to-end document tests: upload → ingest → hybrid retrieval → cited answer.

These run against the real pipeline (real PDF parsing, deterministic test embeddings, the SQL
vector store) with the extractive LLM provider, so they assert the retrieval
half is genuinely working without needing an API key.
"""

from __future__ import annotations

import asyncio

import pytest

from app.services.ingestion import _process_next_document

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _wait_for_status(client, headers, document_id, expected="ready", timeout: float = 120.0):
    """Poll a document until ingestion finishes; fail loudly if it doesn't."""
    deadline = asyncio.get_running_loop().time() + timeout
    status = "queued"
    while asyncio.get_running_loop().time() < deadline:
        await _process_next_document()
        response = await client.get(f"/api/documents/{document_id}/status", headers=headers)
        assert response.status_code == 200
        body = response.json()
        status = body["status"]
        if status not in {"queued", "processing"}:
            assert status == expected, body
            return body
        await asyncio.sleep(0.1)
    pytest.fail(f"document stuck in '{status}' after {timeout}s")


class TestUploadValidation:
    async def test_rejects_unsupported_file_type(self, client, user_factory):
        headers, _ = await user_factory()
        response = await client.post(
            "/api/documents",
            headers=headers,
            files={"file": ("notes.txt", b"plain text", "text/plain")},
        )
        assert response.status_code == 415

    async def test_upload_requires_authentication(self, client, sample_pdf):
        response = await client.post(
            "/api/documents",
            files={"file": ("x.pdf", sample_pdf, "application/pdf")},
        )
        assert response.status_code == 401


class TestIngestionAndRetrieval:
    async def test_upload_ingests_and_reports_chunk_counts(self, client, user_factory, sample_pdf):
        headers, _ = await user_factory()
        upload = await client.post(
            "/api/documents",
            headers=headers,
            files={"file": ("agreement.pdf", sample_pdf, "application/pdf")},
        )
        assert upload.status_code == 201
        assert upload.json()["status"] == "queued"

        await _wait_for_status(client, headers, upload.json()["id"])

        listing = await client.get("/api/documents", headers=headers)
        document = next(d for d in listing.json() if d["id"] == upload.json()["id"])
        assert document["status"] == "ready"
        assert document["chunk_count"] > 0
        assert document["page_count"] >= 1

    async def test_question_returns_grounded_answer_with_citations(
        self, client, user_factory, sample_pdf
    ):
        headers, _ = await user_factory()
        upload = await client.post(
            "/api/documents",
            headers=headers,
            files={"file": ("agreement.pdf", sample_pdf, "application/pdf")},
        )
        document_id = upload.json()["id"]
        await _wait_for_status(client, headers, document_id)

        conversation = await client.post(
            "/api/conversations",
            headers=headers,
            json={"title": "Terms", "document_scope": [document_id]},
        )
        assert conversation.status_code == 201

        answer = await client.post(
            f"/api/conversations/{conversation.json()['id']}/messages",
            headers=headers,
            json={"question": "What is the payment term?", "stream": False},
        )
        assert answer.status_code == 200
        message = answer.json()["message"]

        # Retrieval must actually find the clause — this is the regression that
        # previously made every answer "I couldn't find anything relevant".
        # Asserting on the citation rather than the prose keeps this valid for
        # any LLM provider (or the extractive fallback used in CI).
        assert message["citations"], "a grounded answer must carry citations"
        citation = message["citations"][0]
        assert citation["filename"] == "agreement.pdf"
        assert citation["page"] == 1
        assert "Net 30" in citation["snippet"], citation["snippet"]

    async def test_question_with_no_documents_says_so(self, client, user_factory):
        headers, _ = await user_factory()
        conversation = await client.post(
            "/api/conversations", headers=headers, json={"title": "Empty"}
        )
        answer = await client.post(
            f"/api/conversations/{conversation.json()['id']}/messages",
            headers=headers,
            json={"question": "What are the payment terms?", "stream": False},
        )
        assert answer.status_code == 200
        assert answer.json()["message"]["citations"] == []

    async def test_conversation_history_is_persisted(
        self, client, user_factory, sample_pdf, monkeypatch
    ):
        from datetime import UTC, datetime
        from types import SimpleNamespace

        from app.repositories import conversation_repo

        now = datetime.now(UTC)
        monkeypatch.setattr(conversation_repo, "datetime", SimpleNamespace(now=lambda _: now))
        headers, _ = await user_factory()
        upload = await client.post(
            "/api/documents",
            headers=headers,
            files={"file": ("agreement.pdf", sample_pdf, "application/pdf")},
        )
        await _wait_for_status(client, headers, upload.json()["id"])

        conversation = await client.post(
            "/api/conversations", headers=headers, json={"title": "History"}
        )
        conversation_id = conversation.json()["id"]
        await client.post(
            f"/api/conversations/{conversation_id}/messages",
            headers=headers,
            json={"question": "What is the uptime guarantee?", "stream": False},
        )

        messages = await client.get(
            f"/api/conversations/{conversation_id}/messages", headers=headers
        )
        assert messages.status_code == 200
        question, answer = messages.json()
        assert (question["role"], answer["role"]) == ("user", "assistant")
        assert question["created_at"] < answer["created_at"]

    async def test_delete_removes_the_document(self, client, user_factory, sample_pdf):
        headers, _ = await user_factory()
        upload = await client.post(
            "/api/documents",
            headers=headers,
            files={"file": ("temp.pdf", sample_pdf, "application/pdf")},
        )
        document_id = upload.json()["id"]
        await _wait_for_status(client, headers, document_id)

        assert (
            await client.delete(f"/api/documents/{document_id}", headers=headers)
        ).status_code == 204

        listing = await client.get("/api/documents", headers=headers)
        assert document_id not in [d["id"] for d in listing.json()]


class TestHealth:
    async def test_health_reports_configured_backends(self, client):
        response = await client.get("/health")
        assert response.status_code == 200
        body = response.json()

        from app.core.config import settings

        assert body["dependencies"]["redis"]["ok"] is bool(settings.redis_url)
        assert body["dependencies"]["redis"]["required"] is False
        assert body["dependencies"]["database"]["ok"] is True
        assert body["dependencies"]["vector_store"]["backend"] == settings.vector_store
        assert body["status"] == "ok"


@pytest.mark.parametrize(
    ("question", "evidence"),
    [
        ("What are the payment terms?", "Net 30"),
        ("What is the uptime guarantee?", "99.9%"),
        ("What does the termination clause require?", "45 days notice"),
        ("What is the liability cap?", "USD 100,000"),
        ("What does the confidentiality clause require?", "protect confidential information"),
        ("Does this agreement contain an automatic renewal clause?", None),
    ],
)
async def test_contract_questions(client, user_factory, sample_pdf, question, evidence):
    headers, _ = await user_factory()
    uploaded = await client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("service.pdf", sample_pdf)},
    )
    assert uploaded.status_code == 201
    document_id = uploaded.json()["id"]
    await _wait_for_status(client, headers, document_id)
    conversation = await client.post(
        "/api/conversations",
        headers=headers,
        json={"document_scope": [document_id]},
    )
    assert conversation.status_code == 201
    result = await client.post(
        f"/api/conversations/{conversation.json()['id']}/messages",
        headers=headers,
        json={"question": question, "stream": False},
    )
    message = result.json()["message"]
    if evidence is None:
        assert not message["citations"]
        assert "enough evidence" in message["content"]
        return

    source = message["citations"][0]
    assert evidence in message["content"]
    assert f"[{source['marker']}]" in message["content"]
    assert source["page"] == 1
    assert source["document_id"] == document_id
    assert evidence in source["snippet"]
    passages = await client.get(
        f"/api/documents/{document_id}/passages",
        headers=headers,
        params={"chunk_id": source["chunk_id"]},
    )
    assert passages.status_code == 200
    (passage,) = passages.json()
    assert evidence in passage["content"]


async def test_contract_questions_cite_exception_on_next_page(client, user_factory):
    import fitz

    with fitz.open() as pdf:
        first = pdf.new_page()
        first.insert_text((60, 72), "1. CONFIDENTIALITY. The supplier must keep records private.")
        second = pdf.new_page()
        second.insert_text((60, 72), "Disclosure is permitted when required by applicable law.")
        contract = pdf.tobytes()

    headers, _ = await user_factory()
    uploaded = await client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("exception.pdf", contract)},
    )
    assert uploaded.status_code == 201
    document_id = uploaded.json()["id"]
    await _wait_for_status(client, headers, document_id)
    conversation = await client.post(
        "/api/conversations",
        headers=headers,
        json={"document_scope": [document_id]},
    )
    assert conversation.status_code == 201
    result = await client.post(
        f"/api/conversations/{conversation.json()['id']}/messages",
        headers=headers,
        json={"question": "When is disclosure permitted?", "stream": False},
    )
    assert result.status_code == 200, result.text
    answer = result.json()["message"]
    assert "required by applicable law" in answer["content"]
    assert any(
        source["page"] == 2 and "required by applicable law" in source["snippet"]
        for source in answer["citations"]
    )


async def test_duplicate_upload_and_sources_are_account_scoped(client, user_factory, sample_pdf):
    owner, _ = await user_factory()
    stranger, _ = await user_factory()
    file = {"file": ("service.pdf", sample_pdf, "application/octet-stream")}
    first = await client.post("/api/documents", headers=owner, files=file)
    duplicate = await client.post("/api/documents", headers=owner, files=file)
    other = await client.post("/api/documents", headers=stranger, files=file)
    assert (first.status_code, duplicate.status_code, other.status_code) == (201, 200, 201)
    doc_id = first.json()["id"]
    assert doc_id == duplicate.json()["id"] != other.json()["id"]
    await _wait_for_status(client, owner, doc_id)
    await _wait_for_status(client, stranger, other.json()["id"])
    original = await client.get(f"/api/documents/{doc_id}/file", headers=owner)
    assert original.content == sample_pdf
    assert original.headers["cache-control"] == "private, no-store"

    from uuid import UUID

    from app.models.enums import FileType
    from app.services.uploads import original_path

    original_path(UUID(doc_id), FileType.pdf).unlink()
    assert (await client.get(f"/api/documents/{doc_id}/file", headers=owner)).status_code == 404
    restored = await client.post("/api/documents", headers=owner, files=file)
    assert restored.status_code == 200
    assert restored.json()["id"] == doc_id
    assert (await client.get(f"/api/documents/{doc_id}/file", headers=owner)).content == sample_pdf
    for endpoint in ("", "/status", "/passages", "/file"):
        response = await client.get(f"/api/documents/{doc_id}{endpoint}", headers=stranger)
        assert response.status_code == 404
    scope = await client.post(
        "/api/conversations",
        headers=stranger,
        json={"document_scope": [doc_id]},
    )
    assert scope.status_code == 404


async def test_scanned_pdf_fails_and_can_be_retried(client, user_factory):
    import fitz

    headers, _ = await user_factory()
    with fitz.open() as scanned:
        scanned.new_page()
        data = scanned.tobytes()
    uploaded = await client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("scan.pdf", data)},
    )
    assert uploaded.status_code == 201
    path = f"/api/documents/{uploaded.json()['id']}"
    failed = await _wait_for_status(client, headers, uploaded.json()["id"], "failed")
    assert "OCR" in failed["error_reason"]
    retried = await client.post(f"{path}/retry", headers=headers)
    assert retried.status_code == 202
    assert retried.json()["status"] == "queued"
    await _wait_for_status(client, headers, uploaded.json()["id"], "failed")
    assert (await client.get(f"{path}/passages", headers=headers)).status_code == 409


async def test_rejects_a_file_renamed_to_pdf(client, user_factory):
    headers, _ = await user_factory()
    response = await client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("renamed.pdf", b"some plain text", "application/pdf")},
    )
    assert response.status_code == 415


async def test_docx_retains_tables_in_order_without_fabricated_pages(client, user_factory):
    from io import BytesIO

    from docx import Document

    contract = Document()
    contract.add_paragraph("1. Payment")
    table = contract.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Invoice due"
    table.cell(0, 1).text = "60 days"
    contract.add_paragraph("2. Renewal")
    contract.add_paragraph("The parties may renew in writing.")
    stream = BytesIO()
    contract.save(stream)
    headers, _ = await user_factory()
    upload = await client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("service.docx", stream.getvalue())},
    )
    assert upload.status_code == 201
    await _wait_for_status(client, headers, upload.json()["id"])
    path = f"/api/documents/{upload.json()['id']}"
    assert (await client.get(path, headers=headers)).json()["page_count"] is None
    first, second = (await client.get(f"{path}/passages", headers=headers)).json()
    assert first["page_number"] is None
    assert first["section"] == "1. Payment"
    assert "Invoice due | 60 days" in first["content"]
    assert second["section"] == "2. Renewal"

    conversation = await client.post(
        "/api/conversations",
        headers=headers,
        json={"document_scope": [upload.json()["id"]]},
    )
    assert conversation.status_code == 201
    result = await client.post(
        f"/api/conversations/{conversation.json()['id']}/messages",
        headers=headers,
        json={"question": "When is the invoice due?", "stream": False},
    )
    assert result.status_code == 200, result.text
    answer = result.json()["message"]
    assert "60 days" in answer["content"]
    assert any(
        source["page"] is None
        and source["section"] == "1. Payment"
        and "60 days" in source["snippet"]
        for source in answer["citations"]
    )


async def test_summary_uses_only_owned_document_excerpts(client, user_factory, sample_pdf):
    owner, _ = await user_factory()
    stranger, _ = await user_factory()
    upload = await client.post(
        "/api/documents", headers=owner, files={"file": ("agreement.pdf", sample_pdf)}
    )
    assert upload.status_code == 201
    await _wait_for_status(client, owner, upload.json()["id"])
    url = f"/api/documents/{upload.json()['id']}/summarize"
    assert (await client.post(url, headers=stranger)).status_code == 404
    summary = await client.post(url, headers=owner)
    assert summary.status_code == 200
    assert summary.json()["stats"]["provider"] == "extractive"
    assert "Passages from the contract" in summary.json()["summary"]


async def test_clause_analysis_keeps_the_original_for_reanalysis(client, user_factory):
    headers, _ = await user_factory()
    text = b"The customer shall pay all invoices within 30 days."
    response = await client.post(
        "/api/contracts",
        headers=headers,
        data={"title": "Service terms"},
        files={"file": ("terms.txt", text, "text/plain")},
    )
    assert response.status_code == 201, response.text
    contract = response.json()
    assert contract["analysis_source"] == "rules"
    assert contract["obligations"]

    url = f"/api/contracts/{contract['id']}"
    response = await client.post(f"{url}/analyze", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["obligations"] == contract["obligations"]
    assert (await client.delete(url, headers=headers)).status_code == 204
    assert (await client.get(url, headers=headers)).status_code == 404


async def test_clause_analysis_shares_library_original_and_quota(
    client, user_factory, sample_pdf, monkeypatch
):
    from app.core.config import settings

    headers, _ = await user_factory()
    files = {"file": ("terms.pdf", sample_pdf, "application/pdf")}
    analysis = await client.post(
        "/api/contracts", headers=headers, data={"title": "Service terms"}, files=files
    )
    assert analysis.status_code == 201, analysis.text
    report_url = f"/api/contracts/{analysis.json()['id']}"

    monkeypatch.setattr(settings, "user_storage_quota_mb", 0)
    library = await client.post("/api/documents", headers=headers, files=files)
    assert library.status_code == 200, library.text
    doc_id = library.json()["id"]
    await _wait_for_status(client, headers, doc_id)
    doc_url = f"/api/documents/{doc_id}"

    rejected = await client.post(
        "/api/contracts", headers=headers, data={"title": "Another file"},
        files={"file": ("terms.txt", b"The agreement starts on January 15.")},
    )
    assert rejected.status_code == 413
    assert rejected.json()["error"]["code"] == "STORAGE_QUOTA_EXCEEDED"
    deletion = await client.delete(doc_url, headers=headers)
    assert deletion.status_code == 409
    assert deletion.json()["error"]["code"] == "DOCUMENT_IN_USE"
    assert (await client.post(f"{report_url}/analyze", headers=headers)).status_code == 200
    assert (await client.delete(report_url, headers=headers)).status_code == 204
    assert (await client.get(f"{doc_url}/file", headers=headers)).content == sample_pdf
    assert (await client.delete(doc_url, headers=headers)).status_code == 204


async def test_contract_questions_match_numbered_subclause_and_abstain_when_missing(
    client,
    user_factory,
    monkeypatch,
):
    from types import SimpleNamespace

    import fitz

    from app.services import hybrid_retrieval

    with fitz.open() as pdf:
        first = pdf.new_page()
        first.insert_text((60, 72), "4.2(a) The supplier must give 15 days' written notice.")
        first.insert_text((60, 100), "4.2(b) TERMINATION FOR CONVENIENCE")
        first.insert_text(
            (60, 118), "To terminate for convenience, the customer must give at least"
        )
        second = pdf.new_page()
        second.insert_text((60, 72), "60 days' written notice.")
        second.insert_text((60, 100), "4.3 The parties agree to resolve disputes by mediation.")
        contract = pdf.tobytes()

    headers, _ = await user_factory()
    upload = await client.post(
        "/api/documents", headers=headers, files={"file": ("terms.pdf", contract)}
    )
    assert upload.status_code == 201
    doc_id = upload.json()["id"]
    await _wait_for_status(client, headers, doc_id)
    conversation = await client.post(
        "/api/conversations", headers=headers, json={"document_scope": [doc_id]}
    )
    assert conversation.status_code == 201
    url = f"/api/conversations/{conversation.json()['id']}/messages"

    result = await client.post(
        url,
        headers=headers,
        json={
            "question": "How much termination notice is required in Section 4.2(b)?",
            "stream": False,
        },
    )
    assert result.status_code == 200, result.text
    message = result.json()["message"]
    assert "60 days" in message["content"]
    assert "15 days" not in message["content"]
    source = next(item for item in message["citations"] if "60 days" in item["snippet"])
    assert (source["clause_number"], source["page"], source["page_end"]) == ("4.2(b)", 1, 2)
    passage = await client.get(
        f"/api/documents/{doc_id}/passages",
        headers=headers,
        params={"chunk_id": source["chunk_id"]},
    )
    assert passage.status_code == 200
    assert passage.json()[0]["clause_number"] == "4.2(b)"

    missing = await client.post(
        url,
        headers=headers,
        json={
            "question": "How much termination notice is required in Section 4.9?",
            "stream": False,
        },
    )
    assert missing.status_code == 200
    assert not missing.json()["message"]["citations"]
    assert "enough evidence" in missing.json()["message"]["content"]

    # Both notice passages outrank mediation, but the comparison needs both sections.
    monkeypatch.setattr(hybrid_retrieval.settings, "rerank_enabled", True)
    monkeypatch.setattr(hybrid_retrieval.settings, "rerank_top_k", 2)
    monkeypatch.setattr(
        hybrid_retrieval,
        "_reranker",
        SimpleNamespace(predict=lambda pairs: [int("notice" in text) for _, text in pairs]),
    )
    comparison = await client.post(
        url,
        headers=headers,
        json={
            "question": "What notice or mediation is required by Section 4.2 and Section 4.3?",
            "stream": False,
        },
    )
    assert comparison.status_code == 200, comparison.text
    sources = comparison.json()["message"]["citations"]
    assert any(source["clause_number"].startswith("4.2(") for source in sources)
    assert any(source["clause_number"] == "4.3" for source in sources)
