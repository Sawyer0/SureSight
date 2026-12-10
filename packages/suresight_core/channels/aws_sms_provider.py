"""AWS End User Messaging SMS v2 adapter using SigV4 and standard-library HTTP."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import cast
from urllib.error import HTTPError, URLError
from uuid import UUID

from psycopg import Connection
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from suresight_core.channels.delivery_types import Notification, ProviderReceipt
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.channels.resend_provider import HttpTransport, UrlLibTransport


class AwsSmsProvider:
    """Send transactional SMS through AWS End User Messaging SMS v2."""

    def __init__(
        self,
        settings: DeliveryProviderSettings,
        transport: HttpTransport | None = None,
    ) -> None:
        if not settings.text_enabled:
            raise ValueError("AWS SMS is disabled until toll-free registration is approved")
        required = (
            settings.aws_region,
            settings.aws_access_key_id,
            settings.aws_secret_access_key,
            settings.aws_origination_identity,
        )
        if any(value is None for value in required):
            raise ValueError("AWS SMS requires region, credentials, and origination identity")
        self._region = cast(str, settings.aws_region)
        self._access_key = cast(SecretStr, settings.aws_access_key_id).get_secret_value()
        self._secret_key = cast(SecretStr, settings.aws_secret_access_key).get_secret_value()
        self._session_token = (
            settings.aws_session_token.get_secret_value()
            if settings.aws_session_token is not None
            else None
        )
        self._origination_identity = cast(str, settings.aws_origination_identity)
        self._transport = transport or UrlLibTransport()

    def send(
        self, notification: Notification, connection: Connection[tuple[object, ...]]
    ) -> ProviderReceipt:
        """Send to the accepted member's verified phone number in E.164 format."""
        recipient = _recipient_phone(connection, notification.member_id)
        if recipient == "recipient_phone_missing":
            return ProviderReceipt("failed", error_code="recipient_phone_missing")
        if recipient == "recipient_phone_unverified":
            return ProviderReceipt("failed", error_code="recipient_phone_unverified")
        return self._send_number(recipient, notification.body)

    def send_challenge_code(self, phone_e164: str, code: str) -> ProviderReceipt:
        """Send a first-party six-digit verification code to a US phone number."""
        if not _valid_us_phone(phone_e164):
            return ProviderReceipt("failed", error_code="recipient_phone_invalid")
        if len(code) != 6 or not code.isascii() or not code.isdigit():
            raise ValueError("Phone verification code must contain six ASCII digits")
        return self._send_number(
            phone_e164,
            f"Your SureSight verification code is {code}. It expires in 10 minutes.",
        )

    def send_text(self, phone_e164: str, body: str) -> ProviderReceipt:
        """Send a bounded transactional response to a verified US phone number."""
        if not _valid_us_phone(phone_e164):
            return ProviderReceipt("failed", error_code="recipient_phone_invalid")
        if not body.strip() or len(body) > 1600:
            raise ValueError("SMS text must contain between 1 and 1600 characters")
        return self._send_number(phone_e164, body)

    def _send_number(self, recipient: str, body: str) -> ProviderReceipt:
        payload = json.dumps(
            {
                "DestinationPhoneNumber": recipient,
                "MessageBody": body,
                "MessageType": "TRANSACTIONAL",
                "OriginationIdentity": self._origination_identity,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        headers = self._signed_headers(payload, datetime.now(UTC))
        endpoint = f"https://sms-voice.{self._region}.amazonaws.com/v2/sms/outbound"
        try:
            response = self._transport.post(endpoint, headers, payload)
        except (HTTPError, URLError, TimeoutError, RuntimeError):
            return ProviderReceipt("failed", error_code="aws_sms_provider_error")
        return _message_receipt(response)

    def status(self, provider_message_id: str) -> ProviderReceipt:
        """Do not invent a status query unsupported by the configured API contract."""
        if not provider_message_id:
            raise ValueError("provider_message_id is required")
        return ProviderReceipt("failed", error_code="unknown_outcome")

    def _signed_headers(self, payload: bytes, now: datetime) -> dict[str, str]:
        """Build a SigV4 header set for the SMS Voice JSON 1.1 endpoint."""
        host = f"sms-voice.{self._region}.amazonaws.com"
        target = "PinpointSMSVoiceV2.SendTextMessage"
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        short_date = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(payload).hexdigest()
        headers = {
            "content-type": "application/x-amz-json-1.1",
            "host": host,
            "x-amz-date": amz_date,
            "x-amz-target": target,
        }
        if self._session_token is not None:
            headers["x-amz-security-token"] = self._session_token
        canonical_headers = "".join(f"{key}:{headers[key]}\n" for key in sorted(headers))
        signed_headers = ";".join(sorted(headers))
        canonical_request = "\n".join(
            (
                "POST",
                "/v2/sms/outbound",
                "",
                canonical_headers,
                signed_headers,
                payload_hash,
            )
        )
        scope = f"{short_date}/{self._region}/sms-voice/aws4_request"
        string_to_sign = "\n".join(
            (
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            )
        )
        signing_key = _signing_key(self._secret_key.encode("utf-8"), short_date, self._region)
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self._access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        return headers


def _recipient_phone(connection: Connection[tuple[object, ...]], member_id: UUID) -> str:
    row = connection.execute(
        """SELECT user_row.phone_e164, user_row.phone_verified_at FROM app.members member_row
           JOIN app.users user_row ON user_row.id = member_row.user_id
           WHERE member_row.id = %s AND member_row.invite_status = 'accepted'""",
        (member_id,),
    ).fetchone()
    if row is None or row[0] is None:
        return "recipient_phone_missing"
    if not isinstance(row[0], str) or not row[0].startswith("+"):
        raise RuntimeError("Accepted member has an invalid phone number")
    if row[1] is None:
        return "recipient_phone_unverified"
    return row[0]


def _valid_us_phone(phone_e164: str) -> bool:
    return (
        phone_e164.startswith("+1")
        and len(phone_e164) == 12
        and phone_e164[2:].isascii()
        and phone_e164[2:].isdigit()
    )


def _signing_key(secret: bytes, day: str, region: str) -> bytes:
    date_key = hmac.new(b"AWS4" + secret, day.encode("ascii"), hashlib.sha256).digest()
    region_key = hmac.new(date_key, region.encode("ascii"), hashlib.sha256).digest()
    service_key = hmac.new(region_key, b"sms-voice", hashlib.sha256).digest()
    return hmac.new(service_key, b"aws4_request", hashlib.sha256).digest()


def _message_receipt(response: bytes) -> ProviderReceipt:
    try:
        payload = AwsSmsResponse.model_validate_json(response)
    except ValueError as error:
        raise RuntimeError("AWS End User Messaging returned invalid JSON") from error
    return ProviderReceipt("sent", provider_message_id=payload.message_id)


class AwsSmsResponse(BaseModel):
    """Validated AWS End User Messaging success response."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    message_id: str = Field(alias="MessageId")
