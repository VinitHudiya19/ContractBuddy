from __future__ import annotations

import pytest

from app.core.exceptions import LLMProviderError, LLMRateLimitError
from app.providers.llm.groq_provider import _wrap


class _StatusError(Exception):
    """Mirrors the SDK errors that carry an HTTP status."""

    def __init__(self, status_code: int, message: str = "boom") -> None:
        super().__init__(message)
        self.status_code = status_code


def test_provider_rate_limits_are_reported_safely():
    for error in (_StatusError(429), Exception("RATE LIMIT exceeded for model llama")):
        wrapped = _wrap(error)
        assert isinstance(wrapped, LLMRateLimitError)
        assert (wrapped.status_code, wrapped.code) == (429, "LLM_RATE_LIMITED")
        assert "wait" in wrapped.message.lower()
        for detail in ("groq", "org_", "llama", "api_key"):
            assert detail not in wrapped.message.lower()


def test_other_provider_failures_keep_details_private():
    wrapped = _wrap(_StatusError(401, "Rejected provider api_key"))
    assert type(wrapped) is LLMProviderError
    assert wrapped.message == LLMProviderError.message


async def test_hosted_failure_returns_local_citations(monkeypatch):
    from unittest.mock import AsyncMock

    from app.services import generation
    from app.services.hybrid_retrieval import RetrievedChunk

    class UnavailableProvider:
        name = "groq"
        generate = AsyncMock(side_effect=LLMRateLimitError())

    monkeypatch.setattr(generation, "get_llm", UnavailableProvider)
    answer, citations = await generation.answer_question(
        "When is payment due?",
        [RetrievedChunk("passage", "contract", "terms.pdf", 1, "Payment is due within 30 days.")],
    )
    assert "AI generation is unavailable" in answer
    assert "30 days" in answer
    assert citations[0]["chunk_id"] == "passage"


async def test_groq_discards_incomplete_completions(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.core.config import settings
    from app.providers.llm.groq_provider import GroqProvider
    from app.providers.llm.messages import LLMMessage

    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    provider = GroqProvider()
    completion = SimpleNamespace(choices=[SimpleNamespace(finish_reason="length")])
    monkeypatch.setattr(
        provider._client.chat.completions, "create", AsyncMock(return_value=completion)
    )
    with pytest.raises(LLMProviderError):
        await provider.generate([LLMMessage(role="user", content="Summarize this contract.")])
