import asyncio
from logging.config import fileConfig

from alembic import context
from alembic.runtime.environment import NameFilterParentNames
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401
from app.core.config import settings
from app.db.session import Base

if context.config.config_file_name:
    fileConfig(context.config.config_file_name)


def include_name(name: str | None, type_: str, parent_names: NameFilterParentNames) -> bool:
    # PostgreSQL keyword search uses these objects from 0001_initial. SQLite has neither.
    if parent_names.get("table_name") == "document_chunks":
        return (type_, name) not in {
            ("column", "content_tsv"),
            ("index", "ix_document_chunks_content_tsv"),
        }
    return True


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        compare_type=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(settings.resolved_database_url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(
        url=settings.resolved_database_url,
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_online())
