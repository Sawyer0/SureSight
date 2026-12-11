"""Consistent, redacted exception boundaries for FastAPI services."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from suresight_core.domain.errors import SureSightError, disposition_for_code
from suresight_core.jobs.ids import new_ulid, require_ulid
from suresight_core.redaction import redact_sensitive_data

_LOG = logging.getLogger(__name__)


def register_fastapi_error_boundaries(app: FastAPI) -> None:
    """Register the shared domain, HTTP, validation, and fallback boundaries."""

    @app.exception_handler(SureSightError)
    async def coded_error(request: Request, error: SureSightError) -> JSONResponse:
        return coded_error_response(request, error)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        detail = error.detail
        code = "UNAUTHORIZED" if error.status_code == 401 else "HTTP_ERROR"
        return JSONResponse(
            status_code=error.status_code,
            content={"code": code, "detail": detail, "request_id": request_id_for_request(request)},
            headers=error.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        del error
        return JSONResponse(
            status_code=422,
            content={
                "code": "VALIDATION",
                "detail": "The request is invalid",
                "request_id": request_id_for_request(request),
            },
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        _LOG.error(
            "unhandled_service_error",
            extra={
                "error_code": "INTERNAL_ERROR",
                "request_id": request_id_for_request(request),
                "exception_type": type(error).__name__,
                "exception": redact_sensitive_data(str(error)),
            },
        )
        return JSONResponse(
            status_code=500,
            content={
                "code": "INTERNAL_ERROR",
                "detail": "An internal error occurred",
                "request_id": request_id_for_request(request),
            },
        )


def request_id_for_request(request: Request) -> str:
    """Use a validated ingress correlation ID or generate one for this response."""
    state_value: Any = getattr(request.state, "request_id", None)
    if isinstance(state_value, str):
        try:
            return require_ulid(state_value)
        except ValueError:
            pass
    header_value = request.headers.get("x-request-id")
    if header_value is not None:
        try:
            return require_ulid(header_value)
        except ValueError:
            pass
    selected_id = new_ulid()
    request.state.request_id = selected_id
    return selected_id


def coded_error_response(request: Request, error: SureSightError) -> JSONResponse:
    """Build the canonical response for coded failures outside route handlers."""
    disposition = disposition_for_code(error.code)
    failed_closed = disposition.public_code == "INTERNAL_ERROR"
    request_id = request_id_for_request(request)
    response = JSONResponse(
        status_code=disposition.http_status,
        content={
            "code": disposition.public_code,
            "detail": "An internal error occurred" if failed_closed else error.safe_message,
            "request_id": request_id,
        },
    )
    response.headers["X-Request-ID"] = request_id
    return response
