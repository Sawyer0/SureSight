"""Validation for Alexa regional API endpoints."""

from __future__ import annotations

from urllib.parse import urlsplit

_REGIONAL_HOSTS = frozenset(
    {"api.amazonalexa.com", "api.eu.amazonalexa.com", "api.fe.amazonalexa.com"}
)


def validated_alexa_endpoint(endpoint: str) -> str:
    """Return a normalized approved Alexa API origin or reject the endpoint."""
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in _REGIONAL_HOSTS
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Alexa API endpoint is not an approved regional endpoint")
    return f"https://{parsed.hostname}"
