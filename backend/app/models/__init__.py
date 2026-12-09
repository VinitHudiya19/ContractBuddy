"""Register all ORM models before creating or inspecting database metadata."""

from app.models import contract, conversation, document, user  # noqa: F401
