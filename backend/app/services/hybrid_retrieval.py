"""Fuse account-scoped keyword and vector results before optional reranking."""

from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from dataclasses import dataclass
from math import log1p
from uuid import UUID

from sqlalchemy import ColumnElement, bindparam, case, func, or_, select, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import AsyncSessionLocal
from app.db.vector_store import get_vector_store, index_signature
from app.models.document import Document, DocumentChunk
from app.models.enums import DocumentStatus
from app.providers.factory import get_embedder
from app.services.chunking import clause_references

logger = get_logger(__name__)

_RRF_K = 60
_FUSED_LIMIT = 25
_reranker = None
_reranker_load = asyncio.Lock()

# Very common words carry no signal in a LIKE-based lexical match and would
# match nearly every chunk, so they are dropped before building the query.
_STOPWORDS = frozenset(
    """a an and are as at be by for from has have how in is it its of on or that the
    this to was what when where which who why will with does do did can could should
    would about into over under between all any some my your our their""".split()
)
_WORD_RE = re.compile(r"[a-z]+(?:['-][a-z]+)*|\d+(?:[./:,-]\d+)*(?:\([a-z0-9]+\))*")


@dataclass
class RetrievedChunk:
    chunk_id: str
    document_id: str
    filename: str
    page_number: int | None
    content: str
    section: str | None = None
    clause_number: str | None = None
    page_breaks: list[list[int]] | None = None


async def retrieve(
    *,
    user_id: UUID,
    query: str,
    document_scope: list[UUID] | None = None,
) -> list[RetrievedChunk]:
    references = clause_references(query)
    async with AsyncSessionLocal() as session:
        doc_stmt = select(Document.id, Document.filename, Document.index_signature).where(
            Document.user_id == user_id, Document.status == DocumentStatus.ready
        )
        if document_scope is not None:
            doc_stmt = doc_stmt.where(Document.id.in_(document_scope))
        doc_rows = (await session.execute(doc_stmt)).all()
        if not doc_rows:
            return []

        filenames = {doc_id: filename for doc_id, filename, _ in doc_rows}
        searchable_ids = list(filenames)
        if references:
            groups = await _clause_candidates(session, user_id, searchable_ids, references, query)
            if not groups:
                return []
            ids = list(dict.fromkeys(chunk_id for group in groups for chunk_id in group))
            candidates = await _hydrate(session, ids, filenames, user_id)

    if references:
        if len(references) == 1:
            return await _rerank(query, candidates, settings.rerank_top_k)
        ranked = await _rerank(query, candidates, len(candidates))
        return _keep_clause_evidence(ranked, references, groups)

    signature = index_signature()
    vector_scope = [doc_id for doc_id, _, indexed in doc_rows if indexed == signature]

    (vector_ids, vector_ms), (keyword_ids, keyword_ms) = await asyncio.gather(
        _vector_leg(query, user_id, vector_scope),
        _keyword_leg(query, user_id, searchable_ids),
    )

    fused = _rrf_merge(vector_ids, keyword_ids)
    if not fused:
        logger.info(
            "retrieval found no candidates",
            extra={"vector_hits": len(vector_ids), "keyword_hits": len(keyword_ids)},
        )
        return []

    async with AsyncSessionLocal() as session:
        candidates = await _hydrate(session, fused, filenames, user_id)

    rerank_started = time.perf_counter()
    top = await _rerank(query, candidates, settings.rerank_top_k)

    logger.info(
        "retrieval complete",
        extra={
            "vector_hits": len(vector_ids),
            "keyword_hits": len(keyword_ids),
            "candidates": len(candidates),
            "returned": len(top),
            "vector_ms": vector_ms,
            "keyword_ms": keyword_ms,
            "rerank_ms": round((time.perf_counter() - rerank_started) * 1000, 2),
        },
    )
    return top


async def _vector_leg(
    query: str, user_id: UUID, document_ids: list[UUID]
) -> tuple[list[str], float]:
    """
    Vector search leg. Qdrant is optional, so if it is unreachable
    the request degrades to keyword-only rather than failing, but the failure is
    logged loudly so it is never silently mistaken for "no results".
    """
    if not document_ids:
        return [], 0.0
    t = time.perf_counter()
    try:
        embedder = get_embedder()
        vector = await embedder.embed_one(query)
        ids = await get_vector_store().search(
            query_vector=vector,
            user_id=user_id,
            document_ids=document_ids,
            top_k=settings.vector_top_k,
        )
        return ids, round((time.perf_counter() - t) * 1000, 2)
    except Exception as exc:
        logger.warning(
            "vector leg unavailable, falling back to keyword-only retrieval",
            extra={"error": type(exc).__name__},
        )
        return [], round((time.perf_counter() - t) * 1000, 2)


def _query_terms(query: str) -> list[str]:
    """Lowercase content words from the query, longest first, capped at 12."""
    words = _WORD_RE.findall(query.lower())
    terms = [w for w in words if (len(w) > 2 or w.isdigit()) and w not in _STOPWORDS]
    if not terms:  # a query made only of stopwords still deserves an attempt
        terms = [w for w in words if len(w) > 1]
    unique = list(dict.fromkeys(terms))
    unique.sort(key=len, reverse=True)
    return unique[:12]


async def _keyword_leg(
    query: str, user_id: UUID, document_ids: list[UUID]
) -> tuple[list[str], float]:
    """Rank an account-scoped lexical shortlist with BM25."""
    t = time.perf_counter()
    terms = _query_terms(query)
    if not terms:
        return [], 0.0
    dialect = ""
    try:
        async with AsyncSessionLocal() as session:
            dialect = session.get_bind().dialect.name
            if dialect == "postgresql":
                rows = await _keyword_postgres(session, terms, user_id, document_ids)
            else:
                rows = await _keyword_generic(session, terms, user_id, document_ids)
        ids = _bm25_rank(rows, terms)[: settings.keyword_top_k]
    except Exception as exc:
        logger.error(
            "keyword leg failed",
            extra={"dialect": dialect, "error": type(exc).__name__},
        )
        ids = []
    return ids, round((time.perf_counter() - t) * 1000, 2)


async def _keyword_postgres(
    session: AsyncSession, terms: list[str], user_id: UUID, document_ids: list[UUID]
) -> list[tuple[str, str]]:
    """`content_tsv` is a generated column with a GIN index (see migrations)."""
    stmt = text(
        """
        SELECT id::text AS chunk_id, content
        FROM document_chunks
        WHERE user_id = :user_id
          AND document_id IN :doc_ids
          AND content_tsv @@ to_tsquery('english', :query)
        ORDER BY ts_rank(content_tsv, to_tsquery('english', :query)) DESC, id
        LIMIT :candidate_limit
        """
    ).bindparams(
        bindparam("user_id", type_=PG_UUID(as_uuid=True)),
        bindparam("doc_ids", expanding=True, type_=PG_UUID(as_uuid=True)),
    )
    lexemes = re.findall(r"[a-z0-9]+", " ".join(terms))
    result = await session.execute(
        stmt,
        {
            "user_id": user_id,
            "doc_ids": document_ids,
            "query": " | ".join(dict.fromkeys(lexemes)),
            "candidate_limit": max(100, settings.keyword_top_k * 4),
        },
    )
    return [(row.chunk_id, row.content) for row in result]


async def _keyword_generic(
    session: AsyncSession, terms: list[str], user_id: UUID, document_ids: list[UUID]
) -> list[tuple[str, str]]:
    matches = [func.lower(DocumentChunk.content).like(f"%{term}%") for term in terms]
    score: ColumnElement[int] = case((matches[0], 1), else_=0)
    for match in matches[1:]:
        score = score + case((match, 1), else_=0)
    rows = await session.execute(
        select(DocumentChunk.id, DocumentChunk.content)
        .where(
            DocumentChunk.user_id == user_id,
            DocumentChunk.document_id.in_(document_ids),
            or_(*matches),
        )
        .order_by(score.desc(), DocumentChunk.id)
        .limit(max(100, settings.keyword_top_k * 4))
    )
    return [(str(row.id), row.content) for row in rows]


def _bm25_rank(rows: list[tuple[str, str]], terms: list[str]) -> list[str]:
    if not rows:
        return []
    counts = [Counter(_WORD_RE.findall(content.lower())) for _, content in rows]
    lengths = [sum(count.values()) for count in counts]
    average = sum(lengths) / len(rows) or 1
    idf = {}
    for term in terms:
        frequency = sum(term in count for count in counts)
        idf[term] = log1p((len(rows) - frequency + 0.5) / (frequency + 0.5))

    scores = []
    for (chunk_id, _), count, length in zip(rows, counts, lengths, strict=True):
        norm = 1.2 * (0.25 + 0.75 * length / average)
        score = sum(idf[term] * 2.2 * count[term] / (count[term] + norm) for term in terms)
        scores.append((chunk_id, score))
    return [chunk_id for chunk_id, _ in sorted(scores, key=lambda item: item[1], reverse=True)]


async def _clause_candidates(
    session: AsyncSession,
    user_id: UUID,
    document_ids: list[UUID],
    references: list[str],
    question: str,
) -> list[list[str]]:
    groups = []
    per_clause = _FUSED_LIMIT // len(references)
    terms = _query_terms(question)
    for number in references:
        rows = (
            await session.execute(
                select(DocumentChunk.id, DocumentChunk.content)
                .where(
                    DocumentChunk.user_id == user_id,
                    DocumentChunk.document_id.in_(document_ids),
                    or_(
                        DocumentChunk.clause_number == number,
                        DocumentChunk.clause_number.startswith(f"{number}("),
                        DocumentChunk.clause_number.startswith(f"{number}."),
                    ),
                )
                .order_by((DocumentChunk.clause_number == number).desc(), DocumentChunk.chunk_index)
                .limit(100)
            )
        ).all()
        if not rows:
            return []
        ranked = _bm25_rank([(str(row.id), row.content) for row in rows], terms)
        groups.append(ranked[:per_clause])
    return groups


def _keep_clause_evidence(
    ranked: list[RetrievedChunk], references: list[str], groups: list[list[str]]
) -> list[RetrievedChunk]:
    """Keep a passage for each reference before filling the remaining slots."""
    required = {}
    for number, ids in zip(references, groups, strict=True):
        matches = [chunk for chunk in ranked if chunk.chunk_id in ids]
        if not matches:
            return []
        best = next((chunk for chunk in matches if chunk.clause_number == number), matches[0])
        required[best.chunk_id] = best

    remaining = [chunk for chunk in ranked if chunk.chunk_id not in required]
    limit = max(settings.rerank_top_k, len(required))
    return [*required.values(), *remaining[: limit - len(required)]]


def _rrf_merge(vector_ids: list[str], keyword_ids: list[str], k: int = _RRF_K) -> list[str]:
    """
    Reciprocal Rank Fusion: score = sum over legs of 1 / (k + rank).

    Rank-based fusion sidesteps the fact that cosine similarity and BM25 live
    on completely different scales, so no score normalisation is needed.
    """
    scores: dict[str, float] = {}
    for ranked in (vector_ids, keyword_ids):
        for rank, cid in enumerate(ranked):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank + 1)

    return sorted(scores, key=lambda cid: scores[cid], reverse=True)[:_FUSED_LIMIT]


async def _hydrate(
    session: AsyncSession, chunk_ids: list[str], filenames: dict[UUID, str], user_id: UUID
) -> list[RetrievedChunk]:
    """Load full chunk text for the fused ids, preserving fusion order."""
    uuids = []
    for cid in chunk_ids:
        try:
            uuids.append(UUID(cid))
        except (ValueError, AttributeError, TypeError):
            logger.warning("skipping malformed chunk id from search", extra={"chunk_id": cid})
    if not uuids:
        return []

    result = await session.execute(
        select(DocumentChunk)
        .join(Document)
        .where(
            Document.user_id == user_id,
            Document.status == DocumentStatus.ready,
            DocumentChunk.id.in_(uuids),
            DocumentChunk.user_id == user_id,
            DocumentChunk.document_id.in_(list(filenames)),
        )
    )
    chunk_map = {str(c.id): c for c in result.scalars().all()}

    hydrated: list[RetrievedChunk] = []
    for cid in chunk_ids:
        chunk = chunk_map.get(cid)
        if chunk is None:
            continue
        hydrated.append(
            RetrievedChunk(
                chunk_id=cid,
                document_id=str(chunk.document_id),
                filename=filenames[chunk.document_id],
                section=chunk.section,
                clause_number=chunk.clause_number,
                page_breaks=chunk.page_breaks,
                page_number=chunk.page_number,
                content=chunk.content,
            )
        )
    return hydrated


async def _rerank(query: str, chunks: list[RetrievedChunk], top_k: int) -> list[RetrievedChunk]:
    """Score question-passage pairs after candidate selection."""
    global _reranker
    if not settings.rerank_enabled or len(chunks) < 2:
        return chunks[:top_k]

    try:
        if _reranker is None:
            async with _reranker_load:
                if _reranker is None:
                    from sentence_transformers import CrossEncoder

                    _reranker = await asyncio.to_thread(
                        CrossEncoder,
                        settings.reranker_model,
                        device="cpu",
                        revision=settings.reranker_revision,
                        trust_remote_code=False,
                        automodel_args={"use_safetensors": True},
                    )

        pairs = [[query, f"{c.section or ''}\n{c.content}".strip()] for c in chunks]
        scores = await asyncio.to_thread(_reranker.predict, pairs)

        ranked = sorted(
            zip(scores, chunks, strict=True), key=lambda result: float(result[0]), reverse=True
        )
        return [chunk for _, chunk in ranked[:top_k]]
    except Exception as exc:
        logger.warning(
            "reranker unavailable, using retrieval order",
            extra={"error": type(exc).__name__},
        )
        return chunks[:top_k]
