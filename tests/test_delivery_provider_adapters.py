"""Deterministic tests for configured provider protocols and payload security."""

from __future__ import annotations

import base64
import hmac
import json
from datetime import UTC, datetime
from email.message import Message
from io import BytesIO
from typing import cast
from urllib.error import HTTPError, URLError
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from psycopg import Connection
from pydantic import SecretStr

from support_keys import SureSightTestKeys
from suresight_core.channels.delivery_types import Notification
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.channels.resend_provider import (
    ResendEmailProvider,
    render_email,
    render_sign_in_code,
    render_waitlist_confirmation,
)
from suresight_core.channels.resend_webhooks import apply_resend_webhook
from suresight_core.channels.web_push_provider import WebPushProvider


class FakeTransport:
    """Capture provider requests without sending network traffic."""

    def __init__(self, response: bytes = b'{"id":"provider-message"}') -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, str], bytes]] = []

    def post(self, url: str, headers: dict[str, str], body: bytes) -> bytes:
        self.calls.append((url, headers, body))
        return self.response


class FakeCursor:
    """Return deterministic rows to provider read paths."""

    def __init__(
        self,
        row: tuple[object, ...] | None = None,
        rows: list[tuple[object, ...]] | None = None,
    ) -> None:
        self._row = row
        self._rows = rows or []

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class FakeConnection:
    """Provide only the psycopg result behavior used by adapter tests."""

    def __init__(
        self,
        email_row: tuple[object, ...] | None = None,
        push_rows: list[tuple[object, ...]] | None = None,
        email_cap_available: bool = True,
        suppressed: bool = False,
    ) -> None:
        self.email_row = email_row
        self.push_rows = push_rows or []
        self.email_cap_available = email_cap_available
        self.suppressed = suppressed
        self.last_cap_query: tuple[str, tuple[object, ...]] | None = None

    def execute(self, query: str, _params: tuple[object, ...]) -> FakeCursor:
        if "user_row.email" in query:
            return FakeCursor(row=self.email_row)
        if "push_subscriptions" in query:
            return FakeCursor(rows=self.push_rows)
        if "email_suppressions" in query:
            return FakeCursor(row=(1,) if self.suppressed else None)
        if "email_provider_daily_caps" in query:
            self.last_cap_query = (query, _params)
            return FakeCursor(row=(1,) if self.email_cap_available else None)
        raise AssertionError("Unexpected provider database query")


class WebhookConnection:
    """Capture webhook state writes with an event table insertion result."""

    def __init__(self, duplicate: bool = False) -> None:
        self.duplicate = duplicate
        self.queries: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, query: str, params: tuple[object, ...]) -> FakeCursor:
        self.queries.append((query, params))
        if "email_webhook_events" in query:
            return FakeCursor(row=None if self.duplicate else (params[0],))
        return FakeCursor()


def test_local_email_template_escapes_provider_content() -> None:
    notification = Notification(
        home_id=uuid4(),
        member_id=uuid4(),
        kind="camera_check",
        request_id="01JGFJJZ00A000000000000000",
        body="<script>alert(1)</script>",
    )
    subject, text_body, html_body = render_email(notification)
    assert subject == "A camera was checked at home"
    assert notification.body in text_body
    assert "&lt;script&gt;" in html_body
    assert "<script>" not in html_body


def test_resend_provider_posts_local_subject_html_and_text() -> None:
    transport = FakeTransport()
    settings = DeliveryProviderSettings(
        environment="local",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, transport)
    notification = Notification(
        home_id=uuid4(),
        member_id=uuid4(),
        kind="camera_check",
        request_id="01JGFJJZ00A000000000000000",
        body="Please check in.",
    )
    connection = cast(Connection[tuple[object, ...]], FakeConnection(("member@example.test",)))
    receipt = provider.send(notification, connection)
    assert receipt.state == "sent"
    assert receipt.provider_message_id == "provider-message"
    assert len(transport.calls) == 1
    url, headers, body = transport.calls[0]
    assert url == "https://api.resend.com/emails"
    assert headers["Authorization"] == "Bearer test-key"
    assert headers["User-Agent"] == "suresight/1.0 (+https://suresight.app)"
    payload = json.loads(body)
    assert payload["to"] == ["member@example.test"]
    assert payload["subject"] == "A camera was checked at home"
    assert "text" in payload and "html" in payload


def test_resend_provider_sends_local_sign_in_code_template() -> None:
    transport = FakeTransport()
    settings = DeliveryProviderSettings(
        environment="development",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, transport)
    connection = cast(Connection[tuple[object, ...]], FakeConnection())

    receipt = provider.send_code("Person@example.test", "123456", connection)

    assert receipt.state == "sent"
    payload = json.loads(transport.calls[0][2])
    assert payload["to"] == ["person@example.test"]
    assert payload["subject"] == "Your SureSight sign-in code"
    assert "123456" in payload["text"]
    assert "123456" in payload["html"]
    assert "10 minutes" in payload["text"]


def test_resend_provider_sends_deletion_receipt_to_captured_address() -> None:
    transport = FakeTransport()
    settings = DeliveryProviderSettings(
        environment="production",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, transport)
    connection = cast(Connection[tuple[object, ...]], FakeConnection())

    receipt = provider.send_account_deletion_confirmation("Holder@example.test", connection)

    assert receipt.state == "sent"
    payload = json.loads(transport.calls[0][2])
    assert payload["to"] == ["holder@example.test"]
    assert payload["subject"] == "Your SureSight data was deleted"
    assert "deletion has completed" in payload["text"]


def test_resend_daily_cap_blocks_a_101st_development_email() -> None:
    transport = FakeTransport()
    settings = DeliveryProviderSettings(
        environment="staging",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, transport)
    connection = cast(
        Connection[tuple[object, ...]],
        FakeConnection(("member@example.test",), email_cap_available=False),
    )
    notification = Notification(
        home_id=uuid4(),
        member_id=uuid4(),
        kind="camera_check",
        request_id="01JGFJJZ00A000000000000000",
        body="Please check in.",
    )

    receipt = provider.send(notification, connection)

    assert receipt.state == "failed"
    assert receipt.error_code == "resend_daily_cap"
    assert transport.calls == []


def test_sign_in_code_template_is_local_and_escapes_code() -> None:
    subject, text_body, html_body = render_sign_in_code("123456")
    assert subject == "Your SureSight sign-in code"
    assert "123456" in text_body
    assert "<strong>123456</strong>" in html_body


def test_resend_webhook_rejects_bad_signature_before_database_access(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    with pytest.raises(ValueError, match="signature is invalid"):
        apply_resend_webhook(
            cast(Connection[tuple[object, ...]], FakeConnection()),
            b'{"type":"email.delivered"}',
            {
                "svix-id": "evt-1",
                "svix-timestamp": str(int(now.timestamp())),
                "svix-signature": "v1,invalid",
            },
            "whsec_" + suresight_test_keys.base64("resend-webhook-signature"),
            now,
        )


def test_resend_webhook_normalizes_complaints_and_deduplicates(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    secret_bytes = suresight_test_keys.raw("resend-webhook-signature")
    secret = "whsec_" + base64.b64encode(secret_bytes).decode("ascii")
    raw_body = json.dumps(
        {
            "type": "email.complained",
            "created_at": "2026-12-09T12:00:00Z",
            "data": {"email_id": "resend-id", "to": ["Person@example.test"]},
        },
        separators=(",", ":"),
    ).encode("utf-8")
    event_id = "evt-complaint"
    timestamp = str(int(now.timestamp()))
    signature = base64.b64encode(
        hmac.digest(
            secret_bytes,
            event_id.encode() + b"." + timestamp.encode() + b"." + raw_body,
            "sha256",
        )
    ).decode("ascii")
    headers = {
        "svix-id": event_id,
        "svix-timestamp": timestamp,
        "svix-signature": f"v1,{signature}",
    }
    connection = WebhookConnection()
    assert apply_resend_webhook(
        cast(Connection[tuple[object, ...]], connection), raw_body, headers, secret, now
    )
    assert connection.queries[1][1] == (
        "failed",
        "email.complained",
        "failed",
        now,
        now,
        "resend-id",
    )
    assert connection.queries[2][1] == ("person@example.test", "complaint", event_id, now)
    assert not apply_resend_webhook(
        cast(Connection[tuple[object, ...]], WebhookConnection(duplicate=True)),
        raw_body,
        headers,
        secret,
        now,
    )


def test_web_push_payload_has_rfc8291_record_header() -> None:
    subscription_private = ec.generate_private_key(ec.SECP256R1())
    subscription_key = subscription_private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    vapid_private = ec.generate_private_key(ec.SECP256R1())
    public_bytes = vapid_private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    private_pem = vapid_private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")
    transport = FakeTransport(b"")
    provider = WebPushProvider(
        DeliveryProviderSettings(
            environment="local",
            vapid_public_key=base64.urlsafe_b64encode(public_bytes).rstrip(b"=").decode("ascii"),
            vapid_private_key_pem=SecretStr(private_pem),
            vapid_subject="mailto:push@example.test",
        ),
        transport,
    )
    encoded_public = base64.urlsafe_b64encode(subscription_key).rstrip(b"=").decode("ascii")
    encoded_auth = base64.urlsafe_b64encode(b"a" * 16).rstrip(b"=").decode("ascii")
    connection = cast(
        Connection[tuple[object, ...]],
        FakeConnection(
            push_rows=[("https://push.example.test/send/1", encoded_public, encoded_auth)]
        ),
    )
    notification = Notification(
        home_id=uuid4(),
        member_id=uuid4(),
        kind="camera_check",
        request_id="01JGFJJZ00A000000000000000",
        body="Please check in.",
    )
    assert provider.send(notification, connection).state == "sent"
    _, headers, encrypted = transport.calls[0]
    assert headers["Content-Encoding"] == "aes128gcm"
    assert len(encrypted) > 16 + 4 + 1 + 65 + 16
    assert encrypted[16:20] == (4096).to_bytes(4, "big")
    assert encrypted[20] == 65
    assert headers["Authorization"].startswith("vapid t=")


def test_waitlist_confirmation_template_matches_copy_and_escapes_url() -> None:
    unsubscribe_url = 'https://suresight.app/unsubscribe.html?token=abc&x="<script>'
    subject, text_body, html_body = render_waitlist_confirmation(unsubscribe_url)
    assert subject == "Your SureSight spot is saved, plus a free week"
    assert "first 7 days of SureSight are free" in text_body
    assert "A 2-minute check to keep your cameras in view" in text_body
    assert "It isn't an emergency service." in text_body
    assert unsubscribe_url in text_body
    assert "<script>" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "&amp;x=" in html_body


def test_resend_waitlist_cap_enforced_in_production_and_isolated() -> None:
    transport = FakeTransport()
    settings = DeliveryProviderSettings(
        environment="production",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, transport)
    fake_conn = FakeConnection(email_cap_available=True)
    receipt = provider.send_waitlist_confirmation(
        "Neighbor@example.test",
        "https://suresight.app/unsubscribe.html?token=valid-token",
        cast(Connection[tuple[object, ...]], fake_conn),
        daily_cap=250,
        usage_day=datetime(2026, 12, 25, tzinfo=UTC).date(),
    )
    assert receipt.state == "sent"
    assert fake_conn.last_cap_query is not None
    _, params = fake_conn.last_cap_query
    assert params[0] == "resend_waitlist"
    assert params[2] == 250
    payload = json.loads(transport.calls[0][2])
    assert payload["to"] == ["neighbor@example.test"]

    blocked_transport = FakeTransport()
    blocked_provider = ResendEmailProvider(settings, blocked_transport)
    blocked_conn = FakeConnection(email_cap_available=False)
    blocked = blocked_provider.send_waitlist_confirmation(
        "neighbor@example.test",
        "https://suresight.app/unsubscribe.html?token=valid-token",
        cast(Connection[tuple[object, ...]], blocked_conn),
        daily_cap=250,
    )
    assert blocked.state == "failed"
    assert blocked.error_code == "resend_daily_cap"
    assert blocked_transport.calls == []

    suppressed_conn = FakeConnection(suppressed=True)
    suppressed = blocked_provider.send_waitlist_confirmation(
        "neighbor@example.test",
        "https://suresight.app/unsubscribe.html?token=valid-token",
        cast(Connection[tuple[object, ...]], suppressed_conn),
        daily_cap=250,
    )
    assert suppressed.state == "failed"
    assert suppressed.error_code == "email_suppressed"


def test_resend_waitlist_rejects_non_positive_cap_and_invalid_email() -> None:
    transport = FakeTransport()
    settings = DeliveryProviderSettings(
        environment="local",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, transport)
    connection = cast(Connection[tuple[object, ...]], FakeConnection())
    with pytest.raises(ValueError):
        provider.send_waitlist_confirmation(
            "bad-email",
            "https://suresight.app/unsubscribe.html?token=abc",
            connection,
            daily_cap=250,
        )
    with pytest.raises(ValueError):
        provider.send_waitlist_confirmation(
            "person@example.test",
            "https://suresight.app/unsubscribe.html?token=abc",
            connection,
            daily_cap=0,
        )


def test_resend_provider_logs_http_error_status_and_truncated_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    error_body = b"cloudflare-block-\nperson@example.test-" + (b"x" * 6000)
    provider_errors: list[HTTPError] = []
    requested_sizes: list[int] = []

    class TrackingBody(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            requested_sizes.append(-1 if size is None else size)
            return super().read(size)

    class FailingHttpTransport:
        def post(self, url: str, headers: dict[str, str], body: bytes) -> bytes:
            del url, headers, body
            error = HTTPError(
                "https://api.resend.com/emails",
                403,
                "Forbidden",
                Message(),
                TrackingBody(error_body),
            )
            provider_errors.append(error)
            raise error

    settings = DeliveryProviderSettings(
        environment="production",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, FailingHttpTransport())
    connection = cast(Connection[tuple[object, ...]], FakeConnection())

    with caplog.at_level("WARNING", logger="suresight_core.channels.resend_provider"):
        receipt = provider.send_code("person@example.test", "123456", connection)

    assert receipt.state == "failed"
    assert receipt.error_code == "email_provider_error"
    record = next(item for item in caplog.records if item.getMessage() == "resend_http_error")
    assert record.__dict__["status"] == 403
    logged_body = str(record.__dict__["body"])
    assert logged_body.startswith("cloudflare-block- [REDACTED]-")
    assert "\n" not in logged_body
    assert len(logged_body) == 300
    assert "person@example.test" not in logged_body
    assert "test-key" not in logged_body
    assert provider_errors[0].fp is not None
    assert provider_errors[0].fp.closed
    assert requested_sizes == [4096]


def test_resend_provider_logs_safe_json_error_fields_without_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    json_error = json.dumps(
        {
            "statusCode": 422,
            "name": "validation_error",
            "message": "Invalid email address person@example.test",
        }
    ).encode("utf-8")

    class FailingJsonTransport:
        def post(self, url: str, headers: dict[str, str], body: bytes) -> bytes:
            del url, headers, body
            raise HTTPError(
                "https://api.resend.com/emails",
                422,
                "Unprocessable Entity",
                Message(),
                BytesIO(json_error),
            )

    settings = DeliveryProviderSettings(
        environment="production",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, FailingJsonTransport())
    connection = cast(Connection[tuple[object, ...]], FakeConnection())

    with caplog.at_level("WARNING", logger="suresight_core.channels.resend_provider"):
        receipt = provider.send_code("person@example.test", "123456", connection)

    assert receipt.state == "failed"
    assert receipt.error_code == "email_provider_error"
    record = next(item for item in caplog.records if item.getMessage() == "resend_http_error")
    assert record.__dict__["status"] == 422
    assert record.__dict__["error_name"] == "validation_error"
    assert record.__dict__["error_status_code"] == 422
    assert "body" not in record.__dict__
    assert "person@example.test" not in str(record.__dict__)


def test_resend_provider_logs_transport_error_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class FailingTransport:
        def post(self, url: str, headers: dict[str, str], body: bytes) -> bytes:
            del url, headers, body
            raise URLError("network unreachable")

    settings = DeliveryProviderSettings(
        environment="local",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, FailingTransport())
    connection = cast(Connection[tuple[object, ...]], FakeConnection())

    with caplog.at_level("WARNING", logger="suresight_core.channels.resend_provider"):
        receipt = provider.send_code("person@example.test", "123456", connection)

    assert receipt.state == "failed"
    assert receipt.error_code == "email_provider_error"
    record = next(item for item in caplog.records if item.getMessage() == "resend_transport_error")
    assert record.__dict__["error_type"] == "URLError"


def test_resend_provider_logs_invalid_success_receipt_separately(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class InvalidReceiptTransport:
        def post(self, url: str, headers: dict[str, str], body: bytes) -> bytes:
            del url, headers, body
            return b"not-json"

    settings = DeliveryProviderSettings(
        environment="production",
        email_provider="resend",
        resend_api_key=SecretStr("test-key"),
        resend_from="SureSight <updates@example.test>",
    )
    provider = ResendEmailProvider(settings, InvalidReceiptTransport())
    connection = cast(Connection[tuple[object, ...]], FakeConnection())

    with caplog.at_level("WARNING", logger="suresight_core.channels.resend_provider"):
        receipt = provider.send_code("person@example.test", "123456", connection)

    assert receipt.state == "failed"
    assert receipt.error_code == "email_provider_error"
    record = next(item for item in caplog.records if item.getMessage() == "resend_invalid_response")
    assert record.__dict__["error_type"] == "ResendInvalidResponseError"
    assert not any(item.getMessage() == "resend_transport_error" for item in caplog.records)
