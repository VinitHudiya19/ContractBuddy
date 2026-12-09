"""Select Qdrant or the local SQL fallback and identify compatible indexes."""

from __future__ import annotations

import json
import struct
from hashlib import sha256
from uuid import UUID

from sqlalchemy import delete, select

from app.core.config import settings
from app.core.logging import get_logger
from app.db.qdrant_client import QdrantVectorStore
from app.db.session import AsyncSessionLocal, Base, engine
from app.models.document import ChunkVector

logger = get_logger(__name__)


def _pack(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


class SqlVectorStore:
    """Search normalized vectors in SQL using a dot product."""

    name = "sql"

    async def ensure_ready(self) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(
                Base.metadata.create_all, tables=[Base.metadata.tables["chunk_vectors"]]
            )

    async def upsert(self, points: list[dict]) -> None:
        if not points:
            return
        # SQLite callers must commit their write transaction before this one opens.
        async with AsyncSessionLocal() as session:
            point_ids = [UUID(str(p["id"])) for p in points]
            await session.execute(delete(ChunkVector).where(ChunkVector.point_id.in_(point_ids)))
            for point in points:
                payload = point["payload"]
                session.add(
                    ChunkVector(
                        point_id=UUID(str(point["id"])),
                        chunk_id=UUID(str(payload["chunk_id"])),
                        user_id=UUID(str(payload["user_id"])),
                        document_id=UUID(str(payload["document_id"])),
                        page_number=payload.get("page_number"),
                        vector=_pack(point["vector"]),
                    )
                )
            await session.commit()

    async def search(
        self,
        *,
        query_vector: list[float],
        user_id: UUID,
        document_ids: list[UUID] | None,
        top_k: int,
    ) -> list[str]:
        if document_ids == [] or not query_vector:
            return []

        import numpy as np

        async with AsyncSessionLocal() as session:
            stmt = select(ChunkVector.chunk_id, ChunkVector.vector).where(
                ChunkVector.user_id == user_id
            )
            if document_ids:
                stmt = stmt.where(ChunkVector.document_id.in_(document_ids))
            rows = (await session.execute(stmt)).all()

        expected_bytes = len(query_vector) * 4
        rows = [row for row in rows if len(row.vector) == expected_bytes]
        if not rows:
            return []

        query = np.asarray(query_vector, dtype=np.float32)
        norm = float(np.linalg.norm(query))
        if norm:
            query = query / norm

        values = np.frombuffer(b"".join(r.vector for r in rows), dtype=np.float32)
        matrix = values.reshape(len(rows), len(query_vector))

        scores = matrix @ query
        best = np.argsort(-scores)[:top_k]
        return [str(rows[i].chunk_id) for i in best]

    async def delete_by_document(self, document_id: UUID) -> None:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(ChunkVector).where(ChunkVector.document_id == document_id))
            await session.commit()

    async def health_check(self) -> bool:
        try:
            async with AsyncSessionLocal() as session:
                await session.execute(select(ChunkVector.point_id).limit(1))
            return True
        except Exception as exc:
            logger.error("sql vector store unhealthy", extra={"error_type": type(exc).__name__})
            return False


VectorStore = QdrantVectorStore | SqlVectorStore
_store: VectorStore | None = None


async def init_vector_store() -> VectorStore:
    """
    Pick and prepare the backend. Called once from the app lifespan.

    `auto` prefers Qdrant and degrades to the SQL store, so the app starts and
    stays fully functional whether or not the docker-compose stack is running.
    """
    global _store
    mode = settings.vector_store

    if mode in ("qdrant", "auto"):
        candidate = None
        try:
            candidate = QdrantVectorStore()
            await candidate.ensure_ready()
            _store = candidate
            logger.info("vector store ready", extra={"backend": "qdrant"})
            return _store
        except Exception as exc:
            if candidate is not None:
                await candidate.close()
            if mode == "qdrant":
                raise
            logger.warning(
                "qdrant unavailable, using built-in SQL vector store",
                extra={"error_type": type(exc).__name__},
            )

    _store = SqlVectorStore()
    await _store.ensure_ready()
    logger.info("vector store ready", extra={"backend": "sql"})
    return _store


def get_vector_store() -> VectorStore:
    """Active backend. Falls back to the SQL store if startup never ran."""
    global _store
    if _store is None:
        _store = SqlVectorStore()
    return _store


async def close_vector_store() -> None:
    global _store
    if isinstance(_store, QdrantVectorStore):
        await _store.close()
    _store = None


def vector_destination() -> str:
    name = get_vector_store().name
    target = [name]
    if name == "qdrant":
        target.extend([settings.qdrant_url, settings.qdrant_collection])
    return sha256(json.dumps(target).encode()).hexdigest()


def index_signature() -> str:
    key = [
        vector_destination(),
        settings.local_embed_model,
        settings.local_embed_revision,
        settings.embedding_dim,
    ]
    return sha256(json.dumps(key).encode()).hexdigest()
