"""Unit tests for the error-boundaries OpenSpec disposition registry."""

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.alexa.progressive import AlexaProgressiveResponseError
from suresight_core.domain.errors import SureSightError, disposition_for_code
from suresight_core.ring.crypto import TokenEncryptionError
from suresight_core.ring.oauth_client import InvalidGrantError, RingTokenRefreshError
from suresight_core.ring.token_rows import RingLinkNotFoundError
from suresight_core.ring.tokens import RingLinkBrokenError


def test_canonical_dispositions_separate_client_and_upstream_failures() -> None:
    """Error boundary requirement: coded failures carry deterministic dispositions."""
    cases = {
        "UNAUTHORIZED": (401, False),
        "VALIDATION": (422, False),
        "FORBIDDEN_ROLE": (403, False),
        "HOME_REQUIRED": (403, False),
        "VIEW_NOT_ALLOWED": (403, False),
        "MEDIA_NOT_ALLOWED": (403, False),
        "DEVICE_NOT_FOUND": (404, False),
        "CONSENT_PENDING": (409, False),
        "DECLINED": (409, False),
        "EXPIRED": (409, False),
        "SUPERSEDED": (409, False),
        "SUBSCRIPTION_INACTIVE": (402, False),
        "RATE_LIMITED": (429, True),
        "NOTIFICATION_UNAVAILABLE": (503, True),
        "RING_INVALID_RESPONSE": (502, False),
        "RING_LINK_ALREADY_ACTIVE": (409, False),
        "RING_ACCOUNT_MISMATCH": (409, False),
        "RING_UNAVAILABLE": (503, True),
    }
    for code, expected in cases.items():
        error = SureSightError(code, "safe detail")
        assert (error.http_status, error.retryable) == expected
        assert error.public_code == code
        assert error.safe_message == "safe detail"


def test_subscription_inactive_retains_safe_entitlement_message() -> None:
    """Stage 4 entitlement errors retain their client-facing code and message."""
    error = SureSightError(
        "SUBSCRIPTION_INACTIVE", "Paid camera features require an active subscription"
    )

    assert disposition_for_code("SUBSCRIPTION_INACTIVE").http_status == 402
    assert error.public_code == "SUBSCRIPTION_INACTIVE"
    assert error.safe_message == "Paid camera features require an active subscription"


def test_ring_account_mismatch_is_a_conflict() -> None:
    """Ring account mismatch remains a safe client conflict in telemetry and HTTP mapping."""
    error = SureSightError("RING_ACCOUNT_MISMATCH", "Different Ring account")

    assert disposition_for_code("RING_ACCOUNT_MISMATCH").http_status == 409
    assert error.http_status == 409
    assert error.retryable is False
    assert error.public_code == "RING_ACCOUNT_MISMATCH"
    assert error.safe_message == "Different Ring account"


def test_unmapped_code_fails_closed_to_internal_error() -> None:
    """Error boundary requirement: unmapped codes become generic HTTP 500 errors."""
    error = SureSightError("UNREGISTERED_CODE", "private diagnostic")

    assert disposition_for_code("UNREGISTERED_CODE").http_status == 500
    assert error.http_status == 500
    assert error.retryable is False
    assert error.public_code == "INTERNAL_ERROR"
    assert error.safe_message == "An internal error occurred"


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_integration_errors_are_coded_suresight_errors() -> None:
    """Error taxonomy requirement: external integration errors share one base type."""
    errors = (
        RingLinkBrokenError("broken"),
        AlexaProgressiveResponseError("progressive"),
        InvalidGrantError("grant"),
        RingTokenRefreshError("refresh"),
        RingLinkNotFoundError("missing"),
        TokenEncryptionError("encryption"),
    )

    assert all(isinstance(error, SureSightError) for error in errors)
