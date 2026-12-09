#!/usr/bin/env bash
set -e

DB_URL="${DATABASE_URL:-}"

# Alembic migrations use PostgreSQL features. SQLite sets up its schema in the app.
case "$DB_URL" in
  *postgres*)
    echo "[entrypoint] waiting for Postgres..."
    python - <<'PY'
import asyncio
import os

import asyncpg

dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg:", "postgresql:", 1)


async def wait():
    for attempt in range(30):
        try:
            conn = await asyncpg.connect(dsn, timeout=3)
            await conn.close()
            return
        except Exception as exc:
            print(f"[entrypoint] Postgres not ready ({attempt + 1}/30): {type(exc).__name__}")
            await asyncio.sleep(2)
    raise SystemExit("[entrypoint] Postgres never became ready.")


asyncio.run(wait())
PY
    echo "[entrypoint] applying migrations..."
    alembic upgrade head
    ;;
  *)
    echo "[entrypoint] no Postgres configured — the app will create its own schema."
    ;;
esac

echo "[entrypoint] starting: $*"
exec "$@"
