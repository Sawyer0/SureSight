"""Provider-neutral SureSight email templates sent through Resend REST."""

from __future__ import annotations

import html
import json
import logging
import re
from datetime import UTC, date, datetime
from typing import Protocol, cast
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

from psycopg import Connection
from pydantic import BaseModel, ConfigDict

from suresight_core.channels.delivery_types import Notification, ProviderReceipt
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.redaction import redact_sensitive_data

_RESEND_EMAILS_URL = "https://api.resend.com/emails"
_RESEND_USER_AGENT = "suresight/1.0 (+https://suresight.app)"
_EMAIL_CAP = 100
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
_RESEND_ERROR_READ_BYTES = 4096
logger = logging.getLogger(__name__)


class ResendInvalidResponseError(RuntimeError):
    """A successful provider response could not be decoded as a receipt."""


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

    def send_waitlist_confirmation(
        self,
        email: str,
        unsubscribe_url: str,
        connection: Connection[tuple[object, ...]],
        daily_cap: int,
        usage_day: date | None = None,
    ) -> ProviderReceipt:
        """Send a waitlist confirmation using an isolated cap enforced in all environments."""
        target = email.strip().lower()
        if not _valid_email(target):
            raise ValueError("Waitlist email address is invalid")
        if daily_cap <= 0:
            raise ValueError("daily_cap must be positive")
        if not unsubscribe_url.strip():
            raise ValueError("unsubscribe_url is required")
        if _is_suppressed(connection, target):
            return ProviderReceipt("failed", error_code="email_suppressed")
        day = usage_day if usage_day is not None else datetime.now(UTC).date()
        if not _reserve_daily_cap_for_provider(connection, "resend_waitlist", day, daily_cap):
            return ProviderReceipt("failed", error_code="resend_daily_cap")
        subject, text_body, html_body = render_waitlist_confirmation(unsubscribe_url)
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
                    "User-Agent": _RESEND_USER_AGENT,
                },
                payload,
            )
            return _provider_receipt(response)
        except ResendInvalidResponseError as error:
            logger.warning(
                "resend_invalid_response",
                extra={"error_type": type(error).__name__},
            )
            return ProviderReceipt("failed", error_code="email_provider_error")
        except HTTPError as error:
            logger.warning("resend_http_error", extra=_safe_resend_error_extra(error))
            return ProviderReceipt("failed", error_code="email_provider_error")
        except (URLError, TimeoutError, RuntimeError) as error:
            logger.warning(
                "resend_transport_error",
                extra={"error_type": type(error).__name__},
            )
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


def render_waitlist_confirmation(unsubscribe_url: str) -> tuple[str, str, str]:
    """Render the locked SureSight waitlist confirmation email with escaped links."""
    subject = "Your SureSight spot is saved, plus a free week"
    title = "You're on the SureSight waitlist"
    opening = "Thanks for joining! When your spot opens, your first 7 days of SureSight are free."
    checkup_heading = "A 2-minute check to keep your cameras in view"
    checks = (
        "Open the Ring app after dark and look at each camera. "
        "If you can't make out your porch, a nearby light can help.",
        "Make sure each camera still points where you want it. "
        "A bumped doorbell can lose sight of your whole porch.",
        "Look at the battery on any battery camera. "
        "A camera with a dead battery can't see a thing.",
    )
    closing = (
        "Once you're in, Pip runs these checks for you and lets you know when a camera loses its "
        "view or a package has been waiting too long."
    )
    disclaimer = "SureSight helps keep your Ring cameras in view. It isn't an emergency service."
    safe_url = html.escape(unsubscribe_url, quote=True)
    text_checks = "\n".join(f"- {item}" for item in checks)
    html_checks = "".join(f"<li>{html.escape(item)}</li>" for item in checks)
    text_body = (
        f"{title}\n\n{opening}\n\n{checkup_heading}\n{text_checks}\n\n{closing}\n\n"
        f"Changed your mind? You can leave the waitlist here: {unsubscribe_url}\n\n{disclaimer}"
    )
    html_body = (
        f"<main><h1>{html.escape(title)}</h1><p>{html.escape(opening)}</p>"
        f"<h2>{html.escape(checkup_heading)}</h2><ul>{html_checks}</ul>"
        f"<p>{html.escape(closing)}</p>"
        f'<p>Changed your mind? You can leave the waitlist here: <a href="{safe_url}">'
        f"{safe_url}</a></p>"
        f"<p>{html.escape(disclaimer)}</p></main>"
    )
    return subject, text_body, html_body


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
    return _reserve_daily_cap_for_provider(connection, "resend", day, _EMAIL_CAP)


def _reserve_daily_cap_for_provider(
    connection: Connection[tuple[object, ...]], provider: str, day: date, cap: int
) -> bool:
    row = connection.execute(
        """INSERT INTO app.email_provider_daily_caps (provider, usage_day, sent_count)
           VALUES (%s, %s, 1)
           ON CONFLICT (provider, usage_day)
           DO UPDATE SET sent_count = app.email_provider_daily_caps.sent_count + 1
           WHERE app.email_provider_daily_caps.sent_count < %s
           RETURNING sent_count""",
        (provider, day, cap),
    ).fetchone()
    return row is not None


def _safe_resend_error_extra(error: HTTPError) -> dict[str, object]:
    """Extract safe Resend error metadata without echoing email addresses or newlines."""
    try:
        raw_text = error.read(_RESEND_ERROR_READ_BYTES).decode("utf-8", errors="replace")
    except OSError:
        raw_text = ""
    finally:
        error.close()
    extra: dict[str, object] = {"status": error.code}
    if not raw_text:
        return extra
    try:
        parsed: object = json.loads(raw_text)
    except ValueError:
        cleaned = _CONTROL_CHARS.sub(" ", raw_text).strip()
        extra["body"] = str(redact_sensitive_data(cleaned))[:300]
        return extra
    if isinstance(parsed, dict):
        fields = cast(dict[str, object], parsed)
        error_name = fields.get("name")
        if isinstance(error_name, str) and error_name:
            extra["error_name"] = _CONTROL_CHARS.sub(" ", error_name).strip()[:80]
        status_code = fields.get("statusCode")
        if isinstance(status_code, int) and not isinstance(status_code, bool):
            extra["error_status_code"] = status_code
    return extra


def _provider_receipt(response: bytes) -> ProviderReceipt:
    try:
        payload = ResendSendResponse.model_validate_json(response)
    except ValueError as error:
        raise ResendInvalidResponseError("Resend returned invalid JSON") from error
    return ProviderReceipt("sent", provider_message_id=payload.id)


class ResendSendResponse(BaseModel):
    """Validated minimal success response from Resend's email endpoint."""

    model_config = ConfigDict(extra="ignore")

    id: str
