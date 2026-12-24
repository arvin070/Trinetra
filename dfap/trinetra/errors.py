"""Central TRINETRA exception hierarchy and HTTP mapping.

Every TRINETRA error carries a stable machine ``code``, an HTTP status and a
public message that never includes evidence content, credentials or paths.
Errors keep their historical Python base classes (``PermissionError``,
``ValueError``, ``RuntimeError``) so existing ``except`` clauses still work.
"""
from __future__ import annotations

import uuid


class TrinetraError(Exception):
    code = "TRINETRA_ERROR"
    http_status = 500
    public_message = "Internal TRINETRA error"

    def __init__(self, message: str | None = None, *, detail: dict | None = None):
        super().__init__(message or self.public_message)
        self.detail = dict(detail or {})

    def to_public(self, error_id: str | None = None) -> dict:
        body = {"error": self.code, "detail": self.public_text()}
        if error_id:
            body["error_id"] = error_id
        return body

    def public_text(self) -> str:
        # Validation messages are written by TRINETRA code, never echo raw evidence.
        return str(self) if self.http_status < 500 else self.public_message


class AuthenticationRequired(TrinetraError, PermissionError):
    code, http_status, public_message = "AUTHENTICATION_REQUIRED", 401, "Authentication required"

    def public_text(self):
        return self.public_message


class AuthorizationDenied(TrinetraError, PermissionError):
    code, http_status, public_message = "ACCESS_DENIED", 403, "Access denied"

    def public_text(self):
        return self.public_message


class InvalidSource(TrinetraError, ValueError):
    code, http_status, public_message = "INVALID_SOURCE", 422, "Invalid evidence source"


class ValidationFailed(TrinetraError, ValueError):
    code, http_status, public_message = "VALIDATION_FAILED", 422, "Request validation failed"


class NotFound(TrinetraError, KeyError):
    code, http_status, public_message = "NOT_FOUND", 404, "Resource not found"

    def __str__(self):  # KeyError would otherwise quote the message
        return self.args[0] if self.args else self.public_message


class SourceConflict(TrinetraError, ValueError):
    code, http_status, public_message = "CONFLICT", 409, "Conflicting resource state"


class ReviewRequired(TrinetraError, ValueError):
    code, http_status, public_message = "HUMAN_REVIEW_REQUIRED", 409, "Human review required"


class CapacityExceeded(TrinetraError, RuntimeError):
    code, http_status, public_message = "CAPACITY_EXCEEDED", 429, "Processing capacity reached"

    def public_text(self):
        return self.public_message


class EvidenceIntegrityError(TrinetraError, RuntimeError):
    code, http_status, public_message = ("EVIDENCE_INTEGRITY_FAILURE", 409,
                                         "Stored evidence failed integrity verification")

    def public_text(self):
        return self.public_message


class ConfigurationError(TrinetraError, ValueError):
    code, http_status, public_message = "CONFIGURATION_ERROR", 500, "TRINETRA is misconfigured"


def new_error_id() -> str:
    return f"ERR-{uuid.uuid4().hex[:12].upper()}"


def install_exception_handlers(app, logger=None) -> None:
    """Map TRINETRA and permission errors to JSON responses on a FastAPI app."""
    from fastapi.responses import JSONResponse
    from dfap.trinetra.log import get_logger

    log = logger or get_logger("trinetra.api")

    @app.exception_handler(TrinetraError)
    async def trinetra_error(request, exc: TrinetraError):
        error_id = new_error_id()
        level = log.error if exc.http_status >= 500 else log.info
        level("request failed", extra={"error_id": error_id, "error_code": exc.code,
                                       "http_status": exc.http_status, "path": request.url.path})
        headers = {}
        if exc.http_status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        if exc.http_status == 429:
            headers["Retry-After"] = "1"
        return JSONResponse(exc.to_public(error_id), exc.http_status, headers=headers)

    @app.exception_handler(PermissionError)
    async def permission_error(request, exc):
        error_id = new_error_id()
        log.info("access denied", extra={"error_id": error_id, "path": request.url.path})
        return JSONResponse({"error": "ACCESS_DENIED", "detail": "Access denied",
                             "error_id": error_id}, 403)

    import sqlite3 as _sqlite3

    @app.exception_handler(_sqlite3.OperationalError)
    @app.exception_handler(_sqlite3.ProgrammingError)
    async def database_unavailable(request, exc):
        # M16 resilience: a locked, closed or unreadable database is a temporary service condition, not a crash
        error_id = new_error_id()
        log.error("database unavailable", extra={"error_id": error_id, "path": request.url.path,
                                                 "exception": type(exc).__name__})
        return JSONResponse({"error": "DATABASE_UNAVAILABLE", "detail": "The case database is temporarily unavailable",
                             "error_id": error_id}, 503, headers={"Retry-After": "5"})

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        error_id = new_error_id()
        log.exception("unhandled error", extra={"error_id": error_id, "path": request.url.path})
        return JSONResponse({"error": "INTERNAL_ERROR", "detail": "Internal TRINETRA error",
                             "error_id": error_id}, 500)
