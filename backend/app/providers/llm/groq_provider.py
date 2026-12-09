from __future__ import annotations

from typing import cast

from groq import AsyncGroq
from groq.types.chat import ChatCompletionMessageParam

from app.core.config import settings
from app.core.exceptions import LLMProviderError, LLMRateLimitError
from app.providers.llm.messages import LLMMessage


def _wrap(exc: Exception) -> LLMProviderError:
    """Convert an SDK error to ours, keeping rate limits separate."""
    if getattr(exc, "status_code", None) == 429 or "rate limit" in str(exc).lower():
        return LLMRateLimitError()
    return LLMProviderError()


class GroqProvider:
    def __init__(self) -> None:
        self._client = AsyncGroq(
            api_key=settings.groq_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
        self._model = settings.groq_model

    @staticmethod
    def _to_payload(messages: list[LLMMessage]) -> list[ChatCompletionMessageParam]:
        return [
            cast(ChatCompletionMessageParam, {"role": message.role, "content": message.content})
            for message in messages
        ]

    async def generate(
        self, messages: list[LLMMessage], *, temperature: float = 0.2, max_tokens: int = 1024
    ) -> str:
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=self._to_payload(messages),
                temperature=temperature,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            raise _wrap(exc) from exc

        if not resp.choices or resp.choices[0].finish_reason != "stop":
            raise LLMProviderError()
        return resp.choices[0].message.content or ""
