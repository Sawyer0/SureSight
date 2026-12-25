"""Machine-readable errors shared by SureSight domain and core packages."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ErrorDisposition:
    """HTTP treatment and safe public identity for a coded application error."""

    http_status: int
    retryable: bool
    public_code: str


ERROR_DISPOSITIONS: Mapping[str, ErrorDisposition] = MappingProxyType(
    {
        "VALIDATION": ErrorDisposition(422, False, "VALIDATION"),
        "NOT_ALLOWED": ErrorDisposition(409, False, "NOT_ALLOWED"),
        "FORBIDDEN_ROLE": ErrorDisposition(403, False, "FORBIDDEN_ROLE"),
        "HOME_REQUIRED": ErrorDisposition(403, False, "HOME_REQUIRED"),
        "VIEW_NOT_ALLOWED": ErrorDisposition(403, False, "VIEW_NOT_ALLOWED"),
        "MEDIA_NOT_ALLOWED": ErrorDisposition(403, False, "MEDIA_NOT_ALLOWED"),
        "UNAUTHORIZED": ErrorDisposition(401, False, "UNAUTHORIZED"),
        "LIVE_VIEW_UNAUTHORIZED": ErrorDisposition(401, False, "LIVE_VIEW_UNAUTHORIZED"),
        "NOT_FOUND": ErrorDisposition(404, False, "NOT_FOUND"),
        "DEVICE_NOT_FOUND": ErrorDisposition(404, False, "DEVICE_NOT_FOUND"),
        "MEDIA_NOT_FOUND": ErrorDisposition(404, False, "MEDIA_NOT_FOUND"),
        "RING_DEVICE_NOT_AVAILABLE": ErrorDisposition(404, False, "RING_DEVICE_NOT_AVAILABLE"),
        "CONFLICT": ErrorDisposition(409, False, "CONFLICT"),
        "DECLINED": ErrorDisposition(409, False, "DECLINED"),
        "EXPIRED": ErrorDisposition(409, False, "EXPIRED"),
        "SUPERSEDED": ErrorDisposition(409, False, "SUPERSEDED"),
        "CONSENT_PENDING": ErrorDisposition(409, False, "CONSENT_PENDING"),
        "LATER_USED": ErrorDisposition(409, False, "LATER_USED"),
        "NOT_REVERSIBLE": ErrorDisposition(409, False, "NOT_REVERSIBLE"),
        "INVALID_FLOW": ErrorDisposition(400, False, "INVALID_FLOW"),
        "SUBSCRIPTION_INACTIVE": ErrorDisposition(402, False, "SUBSCRIPTION_INACTIVE"),
        "CONSENT_REQUIRED": ErrorDisposition(403, False, "CONSENT_REQUIRED"),
        "LOOK_IN_PAUSED": ErrorDisposition(403, False, "LOOK_IN_PAUSED"),
        "TIME_RANGE_NOT_AUTHORIZED": ErrorDisposition(403, False, "TIME_RANGE_NOT_AUTHORIZED"),
        "RATE_LIMITED": ErrorDisposition(429, True, "RATE_LIMITED"),
        "CONFIGURATION": ErrorDisposition(500, False, "CONFIGURATION"),
        "NOT_CONFIGURED": ErrorDisposition(503, False, "NOT_CONFIGURED"),
        "DEVICE_OFFLINE": ErrorDisposition(503, True, "DEVICE_OFFLINE"),
        "NOTIFICATION_UNAVAILABLE": ErrorDisposition(503, True, "NOTIFICATION_UNAVAILABLE"),
        "RING_UNAVAILABLE": ErrorDisposition(503, True, "RING_UNAVAILABLE"),
        "ALEXA_API_ERROR": ErrorDisposition(502, True, "ALEXA_API_ERROR"),
        "ALEXA_SMART_HOME_LINK_BROKEN": ErrorDisposition(
            409, False, "ALEXA_SMART_HOME_LINK_BROKEN"
        ),
        "ALEXA_PROGRESSIVE_RESPONSE_FAILED": ErrorDisposition(
            502, True, "ALEXA_PROGRESSIVE_RESPONSE_FAILED"
        ),
        "RING_AUTHORIZATION_FAILED": ErrorDisposition(502, False, "RING_AUTHORIZATION_FAILED"),
        "RING_REQUEST_FAILED": ErrorDisposition(502, True, "RING_REQUEST_FAILED"),
        "RING_TOKEN_REFRESH_FAILED": ErrorDisposition(502, True, "RING_TOKEN_REFRESH_FAILED"),
        "RING_INVALID_RESPONSE": ErrorDisposition(502, False, "RING_INVALID_RESPONSE"),
        "RING_ACCOUNT_MISMATCH": ErrorDisposition(409, False, "RING_ACCOUNT_MISMATCH"),
        "RING_LINK_ALREADY_ACTIVE": ErrorDisposition(409, False, "RING_LINK_ALREADY_ACTIVE"),
        "RING_LINK_BROKEN": ErrorDisposition(409, False, "RING_LINK_BROKEN"),
        "RING_LINK_NOT_FOUND": ErrorDisposition(404, False, "RING_LINK_NOT_FOUND"),
        "TOKEN_ENCRYPTION_FAILED": ErrorDisposition(500, False, "TOKEN_ENCRYPTION_FAILED"),
        "AGENT_RESUME_FAILED": ErrorDisposition(503, True, "AGENT_RESUME_FAILED"),
        "CAMERA_CANT_SEE": ErrorDisposition(422, False, "CAMERA_CANT_SEE"),
        "CAMERA_MOVED": ErrorDisposition(422, False, "CAMERA_MOVED"),
        "LIVE_STREAM_FAILED": ErrorDisposition(502, True, "LIVE_STREAM_FAILED"),
        "LIVE_SESSION_CLOSE_FAILED": ErrorDisposition(502, True, "LIVE_SESSION_CLOSE_FAILED"),
        "LIVE_TRANSPORT_UNVERIFIED": ErrorDisposition(503, False, "LIVE_TRANSPORT_UNVERIFIED"),
        "LIVE_VIEW_UNAVAILABLE": ErrorDisposition(503, True, "LIVE_VIEW_UNAVAILABLE"),
        "INVALID_LIVE_VIEW_CONFIG": ErrorDisposition(500, False, "INVALID_LIVE_VIEW_CONFIG"),
        "MEDIA_DELIVERY_UNAVAILABLE": ErrorDisposition(503, True, "MEDIA_DELIVERY_UNAVAILABLE"),
        "RING_EGRESS_NOT_ALLOWED": ErrorDisposition(403, False, "RING_EGRESS_NOT_ALLOWED"),
        "TAKE_METADATA_ONLY": ErrorDisposition(403, False, "TAKE_METADATA_ONLY"),
        "INTERNAL_ERROR": ErrorDisposition(500, False, "INTERNAL_ERROR"),
    }
)

_INTERNAL_DISPOSITION = ERROR_DISPOSITIONS["INTERNAL_ERROR"]


def disposition_for_code(code: str) -> ErrorDisposition:
    """Return the canonical disposition, failing closed for unknown codes."""
    return ERROR_DISPOSITIONS.get(code, _INTERNAL_DISPOSITION)


class SureSightError(Exception):
    """Base error carrying a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        """Create a coded domain error with a user-safe message."""
        super().__init__(message)
        self.code = code
        disposition = disposition_for_code(code)
        self.http_status = disposition.http_status
        self.retryable = disposition.retryable
        self.public_code = disposition.public_code
        self.safe_message = (
            message if disposition is not _INTERNAL_DISPOSITION else "An internal error occurred"
        )
