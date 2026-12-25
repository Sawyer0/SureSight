"""Provider-neutral SureSight email templates sent through Resend REST."""

from __future__ import annotations

import html
import json
import logging
from datetime import UTC, date, datetime
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

from psycopg import Connection
from pydantic import BaseModel, ConfigDict

from suresight_core.channels.delivery_types import Notification, ProviderReceipt
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.redaction import redact_sensitive_data

_RESEND_EMAILS_URL = "https://api.resend.com/emails"
_EMAIL_CAP = 100
_logger = logging.getLogger(__name__)


class HttpTransport(Protocol):
    """Synchronous HTTP boundary for provider calls and deterministic tests."""

    def post(self, url: str, headers: dict[str, str], body: bytes) -> bytes:
        """Submit an HTTP POST and return the response body."""
        ...


class UrlLibTransport:
    """Use Python's standard HTTP client with a bounded provider deadline."""

    def __init__(self, timeout_seconds: float = 5.0) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._timeout_seconds = timeout_seconds

    def post(self, url: str, headers: dict[str, str], body: bytes) -> bytes:
        request = Request(url, data=body, headers=headers, method="POST")
        with urlopen(request, timeout=self._timeout_seconds) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError("Email provider rejected the request")
            return response.read()


class ResendEmailProvider:
    """Resolve recipient, enforce caps/suppression, render locally, and call Resend."""

    def __init__(
        self,
        settings: DeliveryProviderSettings,
        transport: HttpTransport | None = None,
    ) -> None:
        if settings.email_provider != "resend":
            raise ValueError("ResendEmailProvider requires EMAIL_PROVIDER=resend")
        if settings.resend_api_key is None or settings.resend_from is None:
            raise ValueError("Resend email requires its API key and sender address")
        self._api_key = settings.resend_api_key.get_secret_value()
        self._from = settings.resend_from
        self._environment = settings.environment
        self._transport = transport or UrlLibTransport()

    def send(
        self, notification: Notification, connection: Connection[tuple[object, ...]]
    ) -> ProviderReceipt:
        """Send one locally rendered transactional email without exposing credentials."""
        target = _recipient_email(connection, notification.member_id)
        if target is None:
            return ProviderReceipt("failed", error_code="recipient_email_missing")
        if _is_suppressed(connection, target):
            return ProviderReceipt("failed", error_code="email_suppressed")
        if self._environment in {"local", "development", "staging"} and not _reserve_daily_cap(
            connection, datetime.now(UTC).date()
        ):
            return ProviderReceipt("failed", error_code="resend_daily_cap")
        subject, text_body, html_body = render_email(notification)
        return self._send_email(target, subject, text_body, html_body)

    def send_code(
        self,
        email: str,
        code: str,
        connection: Connection[tuple[object, ...]],
    ) -> ProviderReceipt:
        """Send a locally rendered one-time sign-in code through Resend."""
        target = email.strip().lower()
        if not _valid_email(target):
            raise ValueError("Sign-in email address is invalid")
        if len(code) != 6 or not code.isascii() or not code.isdigit():
            raise ValueError("Sign-in code must contain six ASCII digits")
        if _is_suppressed(connection, target):
            return ProviderReceipt("failed", error_code="email_suppressed")
        if self._environment in {"local", "development", "staging"} and not _reserve_daily_cap(
            connection, datetime.now(UTC).date()
        ):
            return ProviderReceipt("failed", error_code="resend_daily_cap")
        subject, text_body, html_body = render_sign_in_code(code)
        return self._send_email(target, subject, text_body, html_body)

    def send_account_deletion_confirmation(
        self, email: str, connection: Connection[tuple[object, ...]]
    ) -> ProviderReceipt:
        """Send a fixed receipt after the account purge has completed."""
        target = email.strip().lower()
        if not _valid_email(target):
            raise ValueError("Account deletion email address is invalid")
        if _is_suppressed(connection, target):
            return ProviderReceipt("failed", error_code="email_suppressed")
        if self._environment in {"local", "development", "staging"} and not _reserve_daily_cap(
            connection, datetime.now(UTC).date()
        ):
            return ProviderReceipt("failed", error_code="resend_daily_cap")
        subject, text_body, html_body = render_account_deletion_confirmation()
        return self._send_email(target, subject, text_body, html_body)

    def _send_email(
        self, target: str, subject: str, text_body: str, html_body: str
    ) -> ProviderReceipt:
        payload = json.dumps(
            {
                "from": self._from,
                "to": [target],
                "subject": subject,
                "text": text_body,
                "html": html_body,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            response = self._transport.post(
                _RESEND_EMAILS_URL,
                {
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "suresight/1.0 (+https://suresight.app)",
                },
                payload,
            )
            return _provider_receipt(response)
        except HTTPError as exc:
            try:
                raw_body = exc.read()[:300].decode("utf-8", "replace")
            except OSError:
                raw_body = ""
            body = str(redact_sensitive_data(raw_body))
            _logger.warning("resend_http_error", extra={"status": exc.code, "body": body})
            return ProviderReceipt("failed", error_code="email_provider_error")
        except (URLError, TimeoutError, RuntimeError) as exc:
            _logger.warning("resend_transport_error", extra={"exception_type": type(exc).__name__})
            return ProviderReceipt("failed", error_code="email_provider_error")

    def status(self, provider_message_id: str) -> ProviderReceipt:
        """Avoid resending an email when provider outcome cannot be checked safely."""
        if not provider_message_id:
            raise ValueError("provider_message_id is required")
        return ProviderReceipt("failed", error_code="unknown_outcome")


def render_email(notification: Notification) -> tuple[str, str, str]:
    """Render fixed SureSight email framing around a pre-approved message body."""
    title = {
        "watch": "Your scheduled home update",
        "camera_check": "A camera was checked at home",
        "nightly_sweep": "Your overnight home update",
        "storm_check": "Your weather check update",
        "message": "A message from SureSight",
        "confirmation": "A SureSight request needs your review",
        "ring_link_lapsed": "Your Ring link needs attention",
        "condition_alert": "A home condition needs attention",
    }[notification.kind]
    safe_body = html.escape(notification.body)
    return (
        title,
        f"{title}\n\n{notification.body}\n\nSureSight",
        f"<main><h1>{html.escape(title)}</h1><p>{safe_body}</p><p>SureSight</p></main>",
    )


def render_sign_in_code(code: str) -> tuple[str, str, str]:
    """Render a first-party sign-in code without provider-hosted templates."""
    escaped_code = html.escape(code)
    title = "Your SureSight sign-in code"
    text_body = f"{title}\n\n{code}\n\nThis code expires in 10 minutes."
    html_body = (
        f"<main><h1>{html.escape(title)}</h1><p><strong>{escaped_code}</strong></p>"
        "<p>This code expires in 10 minutes.</p></main>"
    )
    return title, text_body, html_body


def render_account_deletion_confirmation() -> tuple[str, str, str]:
    """Render a minimal post-deletion receipt without retaining account details."""
    title = "Your SureSight data was deleted"
    message = "Your SureSight account data deletion has completed."
    return (
        title,
        f"{title}\n\n{message}\n\nSureSight",
        (
            f"<main><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p><p>SureSight</p></main>"
        ),
    )


def _valid_email(address: str) -> bool:
    local_part, separator, domain = address.partition("@")
    return bool(separator and local_part and domain and "@" not in domain and " " not in address)


def _recipient_email(connection: Connection[tuple[object, ...]], member_id: UUID) -> str | None:
    row = connection.execute(
        """SELECT lower(user_row.email) FROM app.members member_row
           JOIN app.users user_row ON user_row.id = member_row.user_id
           WHERE member_row.id = %s AND member_row.invite_status = 'accepted'""",
        (member_id,),
    ).fetchone()
    if row is None or row[0] is None:
        return None
    if not isinstance(row[0], str) or "@" not in row[0]:
        raise RuntimeError("Accepted member has an invalid email address")
    return row[0]


def _is_suppressed(connection: Connection[tuple[object, ...]], address: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM app.email_suppressions WHERE email_address = %s",
        (address.lower(),),
    ).fetchone()
    return row is not None


def _reserve_daily_cap(connection: Connection[tuple[object, ...]], day: date) -> bool:
    row = connection.execute(
        """INSERT INTO app.email_provider_daily_caps (provider, usage_day, sent_count)
           VALUES ('resend', %s, 1)
           ON CONFLICT (provider, usage_day)
           DO UPDATE SET sent_count = app.email_provider_daily_caps.sent_count + 1
           WHERE app.email_provider_daily_caps.sent_count < %s
           RETURNING sent_count""",
        (day, _EMAIL_CAP),
    ).fetchone()
    return row is not None


def _provider_receipt(response: bytes) -> ProviderReceipt:
    try:
        payload = ResendSendResponse.model_validate_json(response)
    except ValueError as error:
        raise RuntimeError("Resend returned invalid JSON") from error
    return ProviderReceipt("sent", provider_message_id=payload.id)


class ResendSendResponse(BaseModel):
    """Validated minimal success response from Resend's email endpoint."""

    model_config = ConfigDict(extra="ignore")

    id: str
