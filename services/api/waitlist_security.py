"""Scoped IP extraction, Turnstile verification, token signing, and CORS for waitlist routes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

from fastapi import HTTPException, Request
from services.api.login_challenges import private_digest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
TurnstilePost = Callable[[str, dict[str, str], bytes, float], bytes]

_TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_NOOP_PREFIX = "noop"
_NOOP_MAX_AGE = timedelta(hours=24)
_WAITLIST_ALLOW_METHODS = "POST, PATCH, OPTIONS"
_WAITLIST_ALLOW_HEADERS = "Accept, Content-Type"


def waitlist_client_ip(request: Request, trusted_proxies: tuple[IPNetwork, ...]) -> str:
    """Resolve client IP from forwarded headers strictly when the peer is a trusted proxy.

    Security assumption: every IP/CIDR configured in ``trusted_proxies`` must strip or
    overwrite client-supplied ``CF-Connecting-IP`` headers before forwarding traffic.
    """
    if request.client is None or not request.client.host:
        raise HTTPException(status_code=400, detail="Source IP is unavailable")
    direct_host = request.client.host
    if not trusted_proxies:
        return direct_host
    direct_addr = _parse_ip(direct_host)
    if direct_addr is None or not _in_networks(direct_addr, trusted_proxies):
        return direct_host
    return _forwarded_client_ip(request, trusted_proxies) or direct_host


def _forwarded_client_ip(request: Request, trusted_proxies: tuple[IPNetwork, ...]) -> str | None:
    """Extract client IP from CF-Connecting-IP or right-to-left X-Forwarded-For."""
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        parsed_cf = _parse_ip(cf_ip.strip())
        if parsed_cf is not None:
            return str(parsed_cf)
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return None
    candidates = [entry.strip() for entry in forwarded.split(",") if entry.strip()]
    for entry in reversed(candidates):
        parsed_entry = _parse_ip(entry)
        if parsed_entry is not None and not _in_networks(parsed_entry, trusted_proxies):
            return str(parsed_entry)
    return None


def verify_turnstile_token(
    token: str | None,
    secret_key: str,
    remote_ip: str,
    timeout_seconds: float = 5.0,
    post_fn: TurnstilePost | None = None,
    expected_hostname: str | None = None,
    expected_action: str | None = None,
) -> bool:
    """Verify a Cloudflare Turnstile token with bounded timeout and optional claim checks."""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    if not token or not token.strip() or not secret_key:
        return False
    bounded_timeout = min(timeout_seconds, 5.0)
    body = urlencode(
        {
            "secret": secret_key,
            "response": token.strip(),
            "remoteip": remote_ip,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    sender = post_fn or _post_form
    try:
        raw_response = sender(_TURNSTILE_VERIFY_URL, headers, body, bounded_timeout)
    except (HTTPError, URLError, TimeoutError, OSError, RuntimeError) as error:
        logger.warning(
            "turnstile_verify_transport_error",
            extra={"error_type": type(error).__name__},
        )
        return False
    try:
        payload = json.loads(raw_response.decode("utf-8"))
    except ValueError:
        logger.warning("turnstile_verify_invalid_json")
        return False
    if not isinstance(payload, dict):
        logger.warning("turnstile_verify_invalid_payload")
        return False
    data = cast(dict[str, object], payload)
    if data.get("success") is not True:
        return False
    return _turnstile_claims_match(data, expected_hostname, expected_action)


def _turnstile_claims_match(
    data: dict[str, object],
    expected_hostname: str | None,
    expected_action: str | None,
) -> bool:
    """Validate optional Turnstile hostname and action claims to stop token replay."""
    if expected_hostname is not None:
        actual_hostname = data.get("hostname")
        if (
            not isinstance(actual_hostname, str)
            or actual_hostname.strip().lower() != expected_hostname.strip().lower()
        ):
            logger.warning("turnstile_verify_hostname_mismatch")
            return False
    if expected_action is not None:
        actual_action = data.get("action")
        if not isinstance(actual_action, str) or actual_action != expected_action:
            logger.warning("turnstile_verify_action_mismatch")
            return False
    return True


def waitlist_token_digest(
    key: bytes, purpose: Literal["survey", "unsubscribe"], token: str
) -> bytes:
    """Compute a domain-separated HMAC-SHA256 digest for stored waitlist tokens."""
    return private_digest(key, f"waitlist-{purpose}:{token}")


def issue_noop_survey_token(key: bytes, now: datetime) -> str:
    """Issue a signed stateless no-op token for duplicate and honeypot responses."""
    issued = int(now.timestamp())
    signature = _sign_noop_timestamp(key, issued)
    return f"{_NOOP_PREFIX}.{issued}.{signature}"


def verify_noop_survey_token(
    key: bytes,
    token: str,
    now: datetime,
    max_age: timedelta = _NOOP_MAX_AGE,
) -> bool:
    """Validate a stateless no-op token without revealing whether an email existed."""
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != _NOOP_PREFIX:
        return False
    try:
        issued = int(parts[1])
    except ValueError:
        return False
    now_seconds = int(now.timestamp())
    if issued > now_seconds + 60:
        return False
    if now_seconds - issued > int(max_age.total_seconds()):
        return False
    expected = _sign_noop_timestamp(key, issued)
    return hmac.compare_digest(parts[2], expected)


class WaitlistCorsMiddleware:
    """Isolate non-credentialed CORS strictly to /waitlist routes for waitlist_origin."""

    def __init__(self, app: ASGIApp, waitlist_origin: str | None) -> None:
        self._app = app
        self._waitlist_origin = waitlist_origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._waitlist_origin is None:
            await self._app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path != "/waitlist" and not path.startswith("/waitlist/"):
            await self._app(scope, receive, send)
            return
        allowed_origin = self._waitlist_origin
        origin = _header_value(scope, b"origin")
        if origin != allowed_origin:
            await self._app(scope, receive, send)
            return
        method = scope.get("method", "")
        if method == "OPTIONS":
            headers = [
                (b"access-control-allow-origin", allowed_origin.encode("ascii")),
                (b"access-control-allow-methods", _WAITLIST_ALLOW_METHODS.encode("ascii")),
                (b"access-control-allow-headers", _WAITLIST_ALLOW_HEADERS.encode("ascii")),
                (b"access-control-max-age", b"600"),
                (b"vary", b"Origin"),
            ]
            await send({"type": "http.response.start", "status": 204, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                raw_headers.append((b"access-control-allow-origin", allowed_origin.encode("ascii")))
                raw_headers.append((b"vary", b"Origin"))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self._app(scope, receive, send_with_cors)


def _in_networks(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address, networks: tuple[IPNetwork, ...]
) -> bool:
    return any(addr in network for network in networks)


def _parse_ip(raw_value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(raw_value)
    except ValueError:
        return None


def _post_form(url: str, headers: dict[str, str], body: bytes, timeout_seconds: float) -> bytes:
    request = UrlRequest(url, data=body, headers=headers, method="POST")
    with urlopen(request, timeout=timeout_seconds) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError("Turnstile verification request failed")
        return response.read()


def _sign_noop_timestamp(key: bytes, issued: int) -> str:
    digest = hmac.digest(key, f"waitlist-noop:{issued}".encode("ascii"), hashlib.sha256)
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _header_value(scope: Scope, header_name: bytes) -> str | None:
    for name, value in scope.get("headers", []):
        if name.lower() == header_name:
            return value.decode("latin-1")
    return None
