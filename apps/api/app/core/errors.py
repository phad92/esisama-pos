from typing import Any

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class AppError(Exception):
    """Structured domain/application error with stable API error code."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


class AuthError(AppError):
    """Authentication failure (401)."""

    def __init__(
        self,
        code: str = "AUTH_INVALID_CREDENTIALS",
        message: str = "Invalid authentication credentials.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code=code, message=message, status_code=status.HTTP_401_UNAUTHORIZED, details=details
        )


class ForbiddenError(AppError):
    """Authorization or entitlement failure (403)."""

    def __init__(
        self,
        code: str = "FORBIDDEN",
        message: str = "You do not have permission to perform this action.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code=code, message=message, status_code=status.HTTP_403_FORBIDDEN, details=details
        )


class NotFoundError(AppError):
    """Resource not found (404)."""

    def __init__(
        self,
        code: str = "NOT_FOUND",
        message: str = "Requested resource was not found.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code=code, message=message, status_code=status.HTTP_404_NOT_FOUND, details=details
        )


class ConflictError(AppError):
    """Conflict or duplicate/collision error (409)."""

    def __init__(
        self,
        code: str = "CONFLICT",
        message: str = "Operation conflicts with existing state.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code=code, message=message, status_code=status.HTTP_409_CONFLICT, details=details
        )


class RateLimitError(AppError):
    """Rate limit exceeded (429)."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(
            code="RATE_LIMITED",
            message="Too many requests. Please retry later.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            details={"retry_after_seconds": retry_after_seconds},
        )


def error_envelope(
    code: str,
    message: str,
    request_id: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build standard API error envelope without stack traces or internal details."""
    return {
        "ok": False,
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        },
    }


def get_request_id(request: Request) -> str:
    """Extract request_id attached by RequestContextMiddleware."""
    rid = getattr(request.state, "request_id", None)
    return str(rid) if rid else "unknown"


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    headers: dict[str, str] = {}
    if (
        exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        and "retry_after_seconds" in exc.details
    ):
        headers["Retry-After"] = str(exc.details["retry_after_seconds"])
    return JSONResponse(
        status_code=exc.status_code,
        content=error_envelope(exc.code, exc.message, get_request_id(request), exc.details),
        headers=headers,
    )


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    safe_errors = [
        {
            "loc": [str(part) for part in err.get("loc", [])],
            "msg": str(err.get("msg", "Invalid value")),
            "type": str(err.get("type", "value_error")),
        }
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=error_envelope(
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            request_id=get_request_id(request),
            details={"errors": safe_errors},
        ),
    )


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=error_envelope(
            code="INTERNAL_ERROR",
            message="An unexpected internal error occurred.",
            request_id=get_request_id(request),
        ),
    )
