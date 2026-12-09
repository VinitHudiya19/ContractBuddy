"""Resolve the signed-in account from a bearer token."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    InactiveUserError,
    InvalidTokenError,
    ServiceUnavailableError,
)
from app.core.security import decode_access_token
from app.db.redis_client import get_redis
from app.db.session import get_db
from app.models.user import User
from app.repositories.user_repo import UserRepository

_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    if credentials is None or not credentials.credentials:
        raise InvalidTokenError("Missing bearer token.")

    payload = decode_access_token(credentials.credentials)
    jti = payload.get("jti")

    if settings.redis_url:
        try:
            if await get_redis().exists(f"token_blacklist:{jti}"):
                raise InvalidTokenError("Token has been revoked.")
        except InvalidTokenError:
            raise
        except Exception as exc:
            if settings.is_production:
                raise ServiceUnavailableError("Session verification is unavailable.") from exc

    try:
        user_id = UUID(payload["sub"])
    except (TypeError, ValueError) as exc:
        raise InvalidTokenError() from exc
    repo = UserRepository(db)
    user = await repo.get_by_id(user_id)
    if user is None:
        raise InvalidTokenError("User no longer exists.")
    if not user.is_active:
        raise InactiveUserError()

    return user
