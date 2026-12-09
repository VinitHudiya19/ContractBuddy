"""
Local sentence-transformers embedding helper.
Loads the model lazily on first use and runs encoding in a worker thread so
the asyncio event loop is never blocked.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from threading import Lock

from app.core.config import settings
from app.core.exceptions import EmbeddingProviderError

_model = None
_model_lock = Lock()


def _model_config(filename: str):
    from sentence_transformers.util import load_file_path

    path = load_file_path(
        settings.local_embed_model, filename, revision=settings.local_embed_revision
    )
    if path is None:
        raise EmbeddingProviderError(f"The pinned embedding model is missing {filename}.")
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_model():
    global _model
    with _model_lock:
        if _model is not None:
            return _model
        try:
            from sentence_transformers import SentenceTransformer, models
        except ImportError as exc:
            raise EmbeddingProviderError("sentence-transformers is not installed.") from exc
        modules = _model_config("modules.json")
        layout = [module["type"] for module in modules]
        standard = [
            "sentence_transformers.models.Transformer", "sentence_transformers.models.Pooling"
        ]
        if layout not in (standard, [*standard, "sentence_transformers.models.Normalize"]):
            raise EmbeddingProviderError("Unsupported module layout in the pinned embedding model.")

        # Load the supported modules explicitly so no module can fall back to pickle weights.
        config = _model_config("sentence_bert_config.json")
        hub = {"revision": settings.local_embed_revision, "trust_remote_code": False}
        transformer = models.Transformer(
            settings.local_embed_model, max_seq_length=config.get("max_seq_length"),
            do_lower_case=config.get("do_lower_case", False),
            model_args={**hub, "use_safetensors": True}, tokenizer_args=dict(hub),
            config_args=dict(hub),
        )
        pooling = models.Pooling(**_model_config(f"{modules[1]['path']}/config.json"))
        layers = [transformer, pooling]
        if len(layout) == 3:
            layers.append(models.Normalize())
        _model = SentenceTransformer(modules=layers, device="cpu")
        return _model


class LocalEmbeddingProvider:
    name = "local"

    async def embed_one(self, text: str) -> list[float]:
        vectors = await self.embed([text])
        return vectors[0]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []

        def _encode() -> list[list[float]]:
            model = _load_model()
            vectors = model.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
            return vectors.tolist()

        try:
            return await asyncio.to_thread(_encode)
        except EmbeddingProviderError:
            raise
        except Exception as exc:
            raise EmbeddingProviderError() from exc
