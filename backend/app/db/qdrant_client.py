"""Qdrant vector storage with account and document filters."""

from __future__ import annotations

from uuid import UUID

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


def _user_filter(user_id: UUID, document_ids: list[UUID] | None) -> models.Filter:
    must: list[models.Condition] = [
        models.FieldCondition(key="user_id", match=models.MatchValue(value=str(user_id)))
    ]
    if document_ids:
        must.append(
            models.FieldCondition(
                key="document_id",
                match=models.MatchAny(any=[str(d) for d in document_ids]),
            )
        )
    return models.Filter(must=must)


class QdrantVectorStore:
    name = "qdrant"

    def __init__(self, client: AsyncQdrantClient | None = None) -> None:
        self.client = (
            client
            if client is not None
            else AsyncQdrantClient(
                url=settings.qdrant_url, api_key=settings.qdrant_api_key, timeout=10
            )
        )
        self.collection = settings.qdrant_collection

    async def close(self) -> None:
        await self.client.close()

    async def ensure_ready(self) -> None:
        """Create the collection if it doesn't exist (idempotent)."""
        collection = self.collection
        if not await self.client.collection_exists(collection):
            try:
                await self.client.create_collection(
                    collection_name=collection,
                    vectors_config=models.VectorParams(
                        size=settings.embedding_dim,
                        distance=models.Distance.COSINE,
                    ),
                )
            except UnexpectedResponse:
                if not await self.client.collection_exists(collection):
                    raise
        info = await self.client.get_collection(collection)
        vectors = info.config.params.vectors
        if not isinstance(vectors, models.VectorParams) or vectors.size != settings.embedding_dim:
            raise ValueError(
                "Qdrant vector size changed. Set QDRANT_COLLECTION to a new collection."
            )

        # Payload indexes make the user_id / document_id filters fast at scale.
        for field in ("user_id", "document_id"):
            if field in info.payload_schema:
                continue
            try:
                await self.client.create_payload_index(
                    collection_name=self.collection,
                    field_name=field,
                    field_schema=models.PayloadSchemaType.KEYWORD,
                )
            except Exception as exc:
                logger.debug(
                    "payload index create skipped",
                    extra={"field": field, "error_type": type(exc).__name__},
                )
        logger.info("qdrant collection ready", extra={"collection": self.collection})

    async def upsert(self, points: list[dict]) -> None:
        if not points:
            return
        await self.client.upsert(
            collection_name=self.collection,
            points=[
                models.PointStruct(id=p["id"], vector=p["vector"], payload=p["payload"])
                for p in points
            ],
            wait=True,
        )

    async def search(
        self,
        *,
        query_vector: list[float],
        user_id: UUID,
        document_ids: list[UUID] | None,
        top_k: int,
    ) -> list[str]:
        """Return ranked chunk IDs for the selected account and documents."""
        if document_ids == []:
            return []
        result = await self.client.query_points(
            collection_name=self.collection,
            query=query_vector,
            query_filter=_user_filter(user_id, document_ids),
            limit=top_k,
            with_payload=["chunk_id"],
        )
        return [
            chunk_id
            for hit in result.points
            if hit.payload and isinstance(chunk_id := hit.payload.get("chunk_id"), str)
        ]

    async def delete_by_document(self, document_id: UUID) -> None:
        """Remove every vector belonging to a document (used on delete/reindex)."""
        await self.client.delete(
            collection_name=self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="document_id",
                            match=models.MatchValue(value=str(document_id)),
                        )
                    ]
                )
            ),
            wait=True,
        )

    async def health_check(self) -> bool:
        try:
            await self.client.get_collections()
            return True
        except Exception:
            return False
