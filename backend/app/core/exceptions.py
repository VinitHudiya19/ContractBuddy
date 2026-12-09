"""
Domain exceptions.

Each one carries a `code` that goes out in the JSON response, plus a default
HTTP status. The handler in `middleware/error_handler.py` turns any `AppError`
into `{"error": {"code", "message", "request_id"}}`, so every endpoint fails in
the same shape.
"""

from __future__ import annotations


class AppError(Exception):
    """Base class for all handled application errors."""

    code: str = "INTERNAL_ERROR"
    status_code: int = 500
    message: str = "An unexpected error occurred."

    def __init__(self, message: str | None = None):
        if message is not None:
            self.message = message
        super().__init__(self.message)


# ---- Auth / access ----
class AuthenticationError(AppError):
    code = "AUTHENTICATION_FAILED"
    status_code = 401
    message = "Invalid credentials."


class InvalidTokenError(AppError):
    code = "INVALID_TOKEN"
    status_code = 401
    message = "Token is invalid or expired."


class InactiveUserError(AppError):
    code = "INACTIVE_USER"
    status_code = 403
    message = "This account has been deactivated."


# ---- Resource errors ----
class NotFoundError(AppError):
    code = "NOT_FOUND"
    status_code = 404
    message = "Resource not found."


class DocumentNotFoundError(NotFoundError):
    code = "DOCUMENT_NOT_FOUND"
    message = "Document not found."


class ConversationNotFoundError(NotFoundError):
    code = "CONVERSATION_NOT_FOUND"
    message = "Conversation not found."


class UserAlreadyExistsError(AppError):
    code = "USER_ALREADY_EXISTS"
    status_code = 409
    message = "An account with this email already exists."


# ---- Validation / input ----
class ValidationError(AppError):
    code = "VALIDATION_ERROR"
    status_code = 422
    message = "Request validation failed."


class UnsupportedFileTypeError(AppError):
    code = "UNSUPPORTED_FILE_TYPE"
    status_code = 415
    message = "Only PDF and DOCX files are supported."


class FileTooLargeError(AppError):
    code = "FILE_TOO_LARGE"
    status_code = 413
    message = "Uploaded file exceeds the maximum allowed size."


class StorageQuotaExceededError(AppError):
    code = "STORAGE_QUOTA_EXCEEDED"
    status_code = 413
    message = "Account storage quota exceeded. Delete existing documents to upload more."


class DocumentNotReadyError(AppError):
    code = "DOCUMENT_NOT_READY"
    status_code = 409
    message = "Document is still processing and cannot be queried yet."


class DocumentInUseError(AppError):
    code = "DOCUMENT_IN_USE"
    status_code = 409
    message = "Delete the linked Clause Analysis reports before deleting this document."


# ---- Infra / providers ----
class RateLimitExceededError(AppError):
    code = "RATE_LIMIT_EXCEEDED"
    status_code = 429
    message = "Too many requests. Please slow down."


class LLMProviderError(AppError):
    code = "LLM_PROVIDER_ERROR"
    status_code = 503
    message = "The language model provider is temporarily unavailable."


class LLMRateLimitError(LLMProviderError):
    """The LLM provider throttled us (not our own rate limiter)."""

    code = "LLM_RATE_LIMITED"
    status_code = 429
    message = "The AI provider's rate limit was reached. Wait a minute and try again."


class EmbeddingProviderError(AppError):
    code = "EMBEDDING_PROVIDER_ERROR"
    status_code = 503
    message = "The embedding provider is temporarily unavailable."


class ServiceUnavailableError(AppError):
    code = "SERVICE_UNAVAILABLE"
    status_code = 503
    message = "A required backend service is unavailable."
