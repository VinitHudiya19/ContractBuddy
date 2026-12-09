"""FastAPI entry point."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import __version__
from app.api.v1 import auth, contracts, conversations, documents, health, users
from app.core.config import settings
from app.core.logging import configure_logging, get_logger, request_id_ctx
from app.db.redis_client import close_redis
from app.db.session import create_tables_if_missing, engine
from app.db.vector_store import close_vector_store, init_vector_store
from app.middleware.error_handler import register_exception_handlers
from app.providers.factory import answer_provider_name
from app.services.ingestion import run_ingestion_worker
from app.services.recovery import retry_document_cleanup, sweep_staging_dir

configure_logging(settings.log_level)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "starting backend server",
        extra={
            "env": settings.app_env,
            "database": "sqlite" if settings.is_sqlite else "postgresql",
            "llm": answer_provider_name(),
        },
    )

    if settings.is_sqlite:
        await create_tables_if_missing()

    store = await init_vector_store()
    sweep_staging_dir()

    ingestion = asyncio.create_task(run_ingestion_worker())
    cleanup = asyncio.create_task(retry_document_cleanup())

    logger.info("startup complete", extra={"vector_store": store.name, "docs": "/docs"})
    try:
        yield
    finally:
        ingestion.cancel()
        cleanup.cancel()
        await asyncio.gather(ingestion, cleanup, return_exceptions=True)
        await close_redis()
        await close_vector_store()
        await engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version=__version__,
    description="Contract Q&A over your own PDF and DOCX contracts, with page-level citations",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
)

_cors_origins = settings.cors_origin_list
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    # Browsers disallow credentials with a wildcard origin.
    allow_credentials="*" not in _cors_origins,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)

register_exception_handlers(app)


class ResponseHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        token = request_id_ctx.set(request_id)

        async def send_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                is_html = headers.get("content-type", "").startswith("text/html")
                is_api = scope["path"].startswith("/api/")
                if is_html or is_api:
                    cache_control = headers.get("Cache-Control")
                    if not cache_control:
                        headers["Cache-Control"] = "no-store"
                    elif "no-store" not in cache_control.lower():
                        headers["Cache-Control"] = f"{cache_control}, no-store"
                if is_html and scope["path"] != "/docs":
                    headers["Content-Security-Policy"] = (
                        "default-src 'self'; script-src 'self'; "
                        "object-src 'none'; base-uri 'none'; form-action 'self'; "
                        "frame-ancestors 'none'; img-src 'self' data:; "
                        "style-src 'self'"
                    )
            await send(message)

        try:
            await self.app(scope, receive, send_headers)
        finally:
            request_id_ctx.reset(token)


class UploadBodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"].rstrip("/") not in {"/api/documents", "/api/contracts"}
        ):
            await self.app(scope, receive, send)
            return

        limit = settings.max_upload_size_bytes + 65536
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and (len(length) > 15 or int(length) > limit):
            response = JSONResponse(
                {"error": {"code": "FILE_TOO_LARGE", "message": "Upload is too large."}},
                status_code=413,
            )
            await response(scope, receive, send)
            return

        received = 0

        async def read() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, "Upload is too large.")
            return message

        await self.app(scope, read, send)


app.add_middleware(UploadBodyLimit)
app.add_middleware(ResponseHeaders)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(documents.router)
app.include_router(documents.reindex_router)
app.include_router(conversations.router)
app.include_router(contracts.router)

# The container and the checkout share the same built asset layout.
_here = Path(__file__).resolve()
for root in (_here.parents[2], _here.parents[1]):
    candidate = root / "frontend" / "dist"
    if (candidate / "index.html").is_file():
        app.add_api_route("/app.html", lambda: RedirectResponse("/"), include_in_schema=False)
        app.mount("/", StaticFiles(directory=str(candidate), html=True), name="frontend")
        logger.info("serving frontend", extra={"path": str(candidate)})
        break
else:
    logger.warning("frontend directory not found; API-only mode")
