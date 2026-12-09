"""
Unit tests for the retrieval building blocks: rank fusion, query tokenising and
chunking. These are pure functions, so they run instantly and pin down the parts
of the pipeline most likely to break silently.
"""

from __future__ import annotations

from app.services.chunking import TextBlock, chunk_blocks, clause_references
from app.services.hybrid_retrieval import _bm25_rank, _query_terms, _rrf_merge


class TestReciprocalRankFusion:
    def test_document_in_both_lists_outranks_either_leg_alone(self):
        # "b" is 2nd in both legs; "a" is 1st in only one. Agreement wins.
        fused = _rrf_merge(["a", "b", "c"], ["d", "b", "e"])
        assert fused[0] == "b"

    def test_preserves_order_when_only_one_leg_has_results(self):
        assert _rrf_merge(["a", "b", "c"], []) == ["a", "b", "c"]
        assert _rrf_merge([], ["x", "y"]) == ["x", "y"]

    def test_returns_empty_for_two_empty_legs(self):
        assert _rrf_merge([], []) == []

    def test_deduplicates_ids_present_in_both_legs(self):
        fused = _rrf_merge(["a", "b"], ["b", "a"])
        assert sorted(fused) == ["a", "b"]

    def test_score_uses_rank_not_position_magnitude(self):
        # With k=60 the gap between rank 1 and rank 2 is small, so a chunk
        # ranked 2nd twice beats a chunk ranked 1st once.
        fused = _rrf_merge(["solo", "shared"], ["other", "shared"])
        assert fused[0] == "shared"


class TestQueryTerms:
    def test_drops_stopwords_and_short_tokens(self):
        terms = _query_terms("What are the payment terms in this agreement?")
        assert "the" not in terms
        assert "are" not in terms
        assert "payment" in terms
        assert "agreement" in terms

    def test_falls_back_when_query_is_all_stopwords(self):
        # A stopword-only query should still produce something to match on
        # rather than silently returning zero results.
        assert _query_terms("what is the") != []

    def test_deduplicates_repeated_words(self):
        terms = _query_terms("payment payment payment schedule")
        assert terms.count("payment") == 1

    def test_is_case_insensitive(self):
        assert _query_terms("PAYMENT Terms") == _query_terms("payment terms")


class TestChunking:
    def test_respects_page_boundaries_for_citations(self):
        pages = [TextBlock("alpha " * 400, 1), TextBlock("beta " * 400, 2)]
        chunks = chunk_blocks(pages, chunk_tokens=100, overlap_tokens=10)
        assert {c.page_number for c in chunks} == {1, 2}

    def test_chunks_overlap_so_context_is_not_severed(self):
        pages = [TextBlock(" ".join(f"w{i}" for i in range(400)), 1)]
        chunks = chunk_blocks(pages, chunk_tokens=100, overlap_tokens=20)
        assert len(chunks) > 1
        first_words = set(chunks[0].content.split())
        second_words = set(chunks[1].content.split())
        assert first_words & second_words, "consecutive chunks should overlap"

    def test_indexes_are_sequential(self):
        pages = [TextBlock(" ".join(f"w{i}" for i in range(600)), 1)]
        chunks = chunk_blocks(pages, chunk_tokens=100, overlap_tokens=10)
        assert [c.index for c in chunks] == list(range(len(chunks)))

    def test_empty_input_produces_no_chunks(self):
        assert chunk_blocks([]) == []
        assert chunk_blocks([TextBlock("   \n  ", 1)]) == []


def test_clause_chunk_keeps_cross_page_text_and_subclause_number():
    chunks = chunk_blocks(
        [
            TextBlock(
                "4.2 Termination\n(a) The supplier shall give 15 days' notice.\n"
                "(b) The customer shall give at least",
                1,
            ),
            TextBlock("60 days' written notice.", 2),
            TextBlock("4.3 Disputes\nThe parties will use mediation.", 2),
        ]
    )
    fragment = next(chunk for chunk in chunks if chunk.clause_number == "4.2(b)")
    assert "give at least\n60 days" in fragment.content
    assert fragment.page_number == 1
    assert fragment.page_breaks == [[fragment.content.index("60 days"), 2]]
    assert "mediation" not in fragment.content
    assert clause_references("How much notice is required in Section 4.2(b)?") == ["4.2(b)"]


def test_bm25_prefers_exact_clause_identifier_and_terms():
    ranked = _bm25_rank(
        [
            ("sibling", "4.2(a) Termination for cause. Written notice is required."),
            ("target", "4.2(b) Termination for convenience. Written notice is required."),
            ("long", "notice " * 80),
        ],
        ["4.2(b)", "notice"],
    )
    assert ranked[0] == "target"


def test_numbered_word_clause_keeps_its_unnumbered_heading():
    chunks = chunk_blocks(
        [
            TextBlock("Ending the agreement", heading=True),
            TextBlock("4.2 The customer may terminate by giving written notice."),
        ]
    )
    clause = next(chunk for chunk in chunks if chunk.clause_number == "4.2")
    assert clause.section == "Ending the agreement"


async def test_local_answer_keeps_uppercase_contract_language(monkeypatch):
    from app.services import generation
    from app.services.hybrid_retrieval import RetrievedChunk

    monkeypatch.setattr(generation, "get_llm", lambda: None)
    quote = "THE CUSTOMER MUST GIVE 60 DAYS' WRITTEN NOTICE."
    chunks = [
        RetrievedChunk(
            "chunk",
            "doc",
            "terms.pdf",
            2,
            f"NOTICE REQUIREMENT.\n{quote}",
            section="4.2. NOTICE REQUIREMENT",
            clause_number="4.2",
        )
    ]
    answer, citations = await generation.answer_question("What notice is required?", chunks)
    assert quote in answer
    assert (citations[0]["snippet"], citations[0]["page"]) == (quote, 2)


def test_pdf_parser_preserves_rows_in_a_ruled_table(tmp_path):
    import fitz

    from app.models.enums import FileType
    from app.services.parsing import parse_document

    path = tmp_path / "invoice.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        for x in (60, 200, 340):
            page.draw_line((x, 120), (x, 175))
        for y in (120, 145, 175):
            page.draw_line((60, y), (340, y))
        page.insert_text((70, 138), "Payment item")
        page.insert_text((210, 138), "Deadline")
        page.insert_text((70, 163), "Final invoice")
        page.insert_text((210, 163), "60 days")
        pdf.save(path)
    blocks, count = parse_document(path, FileType.pdf)
    assert count == 1
    assert any(block.table and "Final invoice | 60 days" in block.text for block in blocks)


def test_answer_points_require_evidence_from_the_current_context():
    import pytest
    from pydantic import ValidationError

    from app.services.generation import AnswerPoint, _render_points, build_context
    from app.services.hybrid_retrieval import RetrievedChunk

    chunks = [RetrievedChunk("chunk-1", "doc-1", "terms.pdf", 3, "Payment is due in 30 days.")]
    _, sources = build_context(chunks)
    good = AnswerPoint(
        text="Payment is due in 30 days.", evidence={"S1": "Payment is due in 30 days."}
    )
    result = _render_points([good], sources, chunks)
    assert result is not None
    answer, used = result
    assert answer.endswith("[S1]")
    assert used[0]["chunk_id"] == "chunk-1"
    assert used[0]["page"] == 3
    wrong_id = AnswerPoint(text=good.text, evidence={"S3": "Payment is due in 30 days."})
    assert _render_points([wrong_id], sources, chunks) is None
    with pytest.raises(ValidationError):
        AnswerPoint(text="Payment is due in 90 days.", evidence={})


def test_separate_quotes_from_the_same_chunk_keep_separate_pages():
    from app.services.generation import AnswerPoint, _render_points, build_context
    from app.services.hybrid_retrieval import RetrievedChunk

    first = "The contract lasts two years."
    second = "The contract renews for one year."
    chunks = [
        RetrievedChunk(
            "chunk",
            "doc",
            "terms.pdf",
            1,
            f"{first}\n{second}",
            clause_number="1.2(b)",
            page_breaks=[[len(first) + 1, 2]],
        )
    ]
    _, sources = build_context(chunks)
    points = [AnswerPoint(text=quote, evidence={"S1": quote}) for quote in (first, second)]
    result = _render_points(points, sources, chunks)
    assert result is not None
    _, citations = result
    assert [(item["marker"], item["page"], item["clause_number"]) for item in citations] == [
        ("S1", 1, "1.2(b)"),
        ("S2", 2, "1.2(b)"),
    ]


def test_comparison_reserves_context_for_both_clauses(monkeypatch):
    from app.core.config import settings
    from app.services.generation import AnswerPoint, _render_points, build_context
    from app.services.hybrid_retrieval import RetrievedChunk

    monkeypatch.setattr(settings, "context_chars", 1000)
    quote = "The customer must give sixty days' written notice."
    chunks = [
        RetrievedChunk("other", "doc", "terms.pdf", 1, "Supporting context. " * 100),
        RetrievedChunk("first", "doc", "terms.pdf", 2, "Payment is due within thirty days. " * 45,
                       clause_number="4.2"),
        RetrievedChunk("second", "doc", "terms.pdf", 3, quote, clause_number="4.3"),
    ]
    sources, citations = build_context(chunks, ["4.2", "4.3"])
    assert [source["clause"] for source in sources] == ["4.2", "4.3"]
    assert sum(len(source["text"]) for source in sources) <= settings.context_chars
    result = _render_points([AnswerPoint(text=quote, evidence={"S2": quote})], citations, chunks)
    assert result is not None
    assert result[1][0]["chunk_id"] == "second"
    assert result[1][0]["page"] == 3


async def test_cross_encoder_reorders_candidates_and_keeps_top_five(monkeypatch):
    from types import SimpleNamespace

    from app.core.config import settings
    from app.services import hybrid_retrieval as search

    chunks = [
        search.RetrievedChunk(str(i), "doc", "terms.pdf", 1, f"Passage {i}") for i in range(25)
    ]
    monkeypatch.setattr(settings, "rerank_enabled", True)
    monkeypatch.setattr(
        search, "_reranker", SimpleNamespace(predict=lambda pairs: range(len(pairs)))
    )
    ranked = await search._rerank("What applies?", chunks, 5)
    assert [result.chunk_id for result in ranked] == ["24", "23", "22", "21", "20"]


async def test_qdrant_filters_owner_and_document_scope():
    from uuid import uuid4

    from qdrant_client import AsyncQdrantClient, models

    from app.core.config import settings
    from app.db.qdrant_client import QdrantVectorStore

    client = AsyncQdrantClient(location=":memory:")
    store = QdrantVectorStore(client)
    owner, stranger = uuid4(), uuid4()
    owned, other_owned, foreign = uuid4(), uuid4(), uuid4()
    vector = [1.0] + [0.0] * (settings.embedding_dim - 1)
    points = [
        {
            "id": str(document_id),
            "vector": vector,
            "payload": {
                "chunk_id": str(document_id),
                "document_id": str(document_id),
                "user_id": str(user_id),
            },
        }
        for user_id, document_id in [(owner, owned), (owner, other_owned), (stranger, foreign)]
    ]
    try:
        await client.create_collection(
            collection_name=settings.qdrant_collection,
            vectors_config=models.VectorParams(
                size=settings.embedding_dim, distance=models.Distance.COSINE
            ),
        )
        await store.ensure_ready()
        await store.upsert(points)
        kwargs = {"query_vector": vector, "user_id": owner, "top_k": 10}
        hits = await store.search(document_ids=[owned, foreign], **kwargs)
        assert hits == [str(owned)]
        assert await store.search(document_ids=[], **kwargs) == []
        await store.delete_by_document(owned)
        hits = await store.search(document_ids=None, **kwargs)
        assert hits == [str(other_owned)]
    finally:
        await store.close()
