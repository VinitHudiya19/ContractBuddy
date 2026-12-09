"""
Test fixtures.

Tests default to temporary SQLite storage and deterministic embeddings.
The storage integration run uses disposable services supplied by CI.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import uuid
from ipaddress import IPv6Address
from pathlib import Path

import pytest
import pytest_asyncio

_test_storage = tempfile.TemporaryDirectory(prefix="contractbuddy-tests-")
_TMP_DIR = Path(_test_storage.name)

os.environ.update(
    {
        "DATABASE_URL": f"sqlite+aiosqlite:///{(_TMP_DIR / 'test.db').as_posix()}",
        "VECTOR_STORE": "sql",
        "UPLOAD_DIR": str(_TMP_DIR / "uploads"),
        "REDIS_URL": "",
        "GROQ_API_KEY": "",  # force the extractive provider: no network calls
        "JWT_SECRET": "test-secret-not-for-production",
        "RERANK_ENABLED": "false",
        "LOCAL_EMBED_REVISION": "",
        "EMBEDDING_DIM": "384",
        "APP_ENV": "test",  # keep the suite fast and offline
    }
)

if postgres := os.environ.get("CONTRACTBUDDY_TEST_DATABASE_URL"):
    os.environ.update(
        DATABASE_URL=postgres,
        VECTOR_STORE="qdrant",
        QDRANT_COLLECTION="contractbuddy_test",
        QDRANT_URL=os.environ["CONTRACTBUDDY_TEST_QDRANT_URL"],
        REDIS_URL=os.environ["CONTRACTBUDDY_TEST_REDIS_URL"],
    )


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def initialised_app():
    """Import the app once and run the same startup the server would."""
    from app.core.config import settings
    from app.db.redis_client import close_redis
    from app.db.session import create_tables_if_missing, engine
    from app.db.vector_store import close_vector_store, init_vector_store
    from app.main import app

    if settings.is_sqlite:
        await create_tables_if_missing()
    if not os.environ.get("CONTRACTBUDDY_TEST_REAL_EMBEDDINGS"):
        from app.providers.factory import get_embedder

        async def hash_embeddings(texts: list[str]) -> list[list[float]]:
            vectors = []
            for text in texts:
                vector = [0.0] * 384
                for word in re.findall(r"[a-z0-9]+", text.lower()):
                    digest = hashlib.blake2s(word.encode(), digest_size=2).digest()
                    vector[int.from_bytes(digest) % len(vector)] += 1
                norm = sum(value * value for value in vector) ** 0.5 or 1
                vectors.append([value / norm for value in vector])
            return vectors

        get_embedder().embed = hash_embeddings
    await init_vector_store()
    yield app
    await close_vector_store()
    await close_redis()
    await engine.dispose()


@pytest_asyncio.fixture(loop_scope="session")
async def client(initialised_app):
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(
        app=initialised_app, client=(str(IPv6Address(uuid.uuid4().int)), 1234)
    )
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest_asyncio.fixture(loop_scope="session")
async def user_factory(client):
    """Register a fresh user and return (auth_headers, user_json)."""

    async def _make(password: str = "Password123") -> tuple[dict, dict]:
        email = f"user-{uuid.uuid4().hex[:10]}@example.com"
        register = await client.post(
            "/api/auth/register",
            json={"email": email, "password": password, "full_name": "Test User"},
        )
        assert register.status_code == 201, register.text

        login = await client.post("/api/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}, register.json()

    return _make


@pytest.fixture
def sample_pdf() -> bytes:
    """A small real PDF so the parser is exercised, not mocked."""
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    lines = [
        "SERVICE AGREEMENT",
        'Between Globex Corporation ("Client") and Initech Systems LLC ("Vendor").',
        "1. PAYMENT. Client shall pay Vendor within Net 30 days of invoice.",
        "2. UPTIME. Vendor guarantees 99.9% monthly availability.",
        "3. TERMINATION. Either party may terminate with 45 days notice.",
        "4. LIABILITY. Total liability shall not exceed USD 100,000.",
        "5. CONFIDENTIALITY. Both parties protect confidential information.",
    ]
    y = 72
    for line in lines:
        page.insert_text((60, y), line, fontsize=11)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data
