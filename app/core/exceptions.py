"""Consistent exception hierarchy and FastAPI error handlers."""

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class TomatoError(Exception):
    """Base application exception producing a consistent JSON error payload."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        code: str = "BAD_REQUEST",
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details


class NotFoundError(TomatoError):
    def __init__(self, message: str = "Resource not found", code: str = "NOT_FOUND") -> None:
        super().__init__(message, status.HTTP_404_NOT_FOUND, code)


class UnauthorizedError(TomatoError):
    def __init__(self, message: str = "Authentication required", code: str = "UNAUTHORIZED") -> None:
        super().__init__(message, status.HTTP_401_UNAUTHORIZED, code)


class ForbiddenError(TomatoError):
    def __init__(self, message: str = "Permission denied", code: str = "FORBIDDEN") -> None:
        super().__init__(message, status.HTTP_403_FORBIDDEN, code)


class ConflictError(TomatoError):
    def __init__(self, message: str = "Resource conflict", code: str = "CONFLICT", details: Any = None) -> None:
        super().__init__(message, status.HTTP_409_CONFLICT, code, details)


class ValidationAppError(TomatoError):
    def __init__(self, message: str, code: str = "VALIDATION_ERROR", details: Any = None) -> None:
        super().__init__(message, status.HTTP_400_BAD_REQUEST, code, details)


class GoneError(TomatoError):
    def __init__(self, message: str, code: str = "EXPIRED") -> None:
        super().__init__(message, status.HTTP_410_GONE, code)


def _error_payload(code: str, message: str, details: Any = None, request_id: str | None = None) -> dict:
    body: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
        }
    }
    if details is not None:
        body["error"]["details"] = details
    if request_id:
        body["error"]["request_id"] = request_id
    return body


def register_exception_handlers(app: FastAPI) -> None:
    """Attach standardized JSON exception handlers to the FastAPI application."""

    @app.exception_handler(TomatoError)
    async def tomato_error_handler(request: Request, exc: TomatoError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(
                code=exc.code,
                message=exc.message,
                details=exc.details,
                request_id=getattr(request.state, "request_id", None),
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        sanitized_errors = []
        for err in exc.errors():
            clean_err = {k: v for k, v in err.items() if k != "ctx"}
            if "ctx" in err:
                clean_err["ctx"] = {ck: str(cv) for ck, cv in err["ctx"].items()}
            sanitized_errors.append(clean_err)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=_error_payload(
                code="REQUEST_VALIDATION_ERROR",
                message="Request validation failed",
                details=sanitized_errors,
                request_id=getattr(request.state, "request_id", None),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code_map = {
            400: "BAD_REQUEST",
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
            409: "CONFLICT",
            410: "GONE",
            429: "TOO_MANY_REQUESTS",
        }
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(
                code=code_map.get(exc.status_code, "HTTP_ERROR"),
                message=str(exc.detail),
                request_id=getattr(request.state, "request_id", None),
            ),
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_error_payload(
                code="INTERNAL_SERVER_ERROR",
                message="An unexpected internal error occurred",
                request_id=getattr(request.state, "request_id", None),
            ),
        )
