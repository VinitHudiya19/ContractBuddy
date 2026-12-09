"""Shared model providers for this process."""

from __future__ import annotations

from functools import lru_cache

from app.core.config import settings
from app.core.logging import get_logger
from app.providers.embeddings.local_embed import LocalEmbeddingProvider
from app.providers.llm.groq_provider import GroqProvider

logger = get_logger(__name__)


@lru_cache(maxsize=1)
def get_llm() -> GroqProvider | None:
    if not settings.groq_api_key:
        return None
    try:
        return GroqProvider()
    except Exception as exc:
        logger.error("Groq initialization failed", extra={"error_type": type(exc).__name__})
        return None


def answer_provider_name() -> str:
    return "groq" if get_llm() else "extractive"


@lru_cache(maxsize=1)
def get_embedder() -> LocalEmbeddingProvider:
    return LocalEmbeddingProvider()
