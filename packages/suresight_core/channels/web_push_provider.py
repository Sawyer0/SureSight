"""Web Push adapter implementing VAPID and RFC 8291 payload encryption."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg import Connection
from pydantic import SecretStr

from suresight_core.channels.delivery_types import Notification, ProviderReceipt
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.channels.resend_provider import HttpTransport, UrlLibTransport

_P256_POINT_LENGTH = 65
_RECORD_SIZE = 4096


class WebPushProvider:
    """Encrypt and submit one notification to a member's registered push endpoints."""

    def __init__(
        self,
        settings: DeliveryProviderSettings,
        transport: HttpTransport | None = None,
    ) -> None:
        parts = (settings.vapid_public_key, settings.vapid_private_key_pem, settings.vapid_subject)
        if any(part is None for part in parts):
            raise ValueError("Web Push requires a VAPID public key, private key PEM, and subject")
        self._public_key = cast(str, settings.vapid_public_key)
        self._subject = cast(str, settings.vapid_subject)
        loaded_private_key = serialization.load_pem_private_key(
            cast(SecretStr, settings.vapid_private_key_pem).get_secret_value().encode("utf-8"),
            password=None,
        )
        if not isinstance(loaded_private_key, ec.EllipticCurvePrivateKey):
            raise ValueError("VAPID private key must be an EC key")
        if not isinstance(loaded_private_key.curve, ec.SECP256R1):
            raise ValueError("VAPID private key must use the P-256 curve")
        private_public_bytes = loaded_private_key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        if _base64url(private_public_bytes) != self._public_key:
            raise ValueError("VAPID public and private keys do not match")
        if not self._subject.startswith(("mailto:", "https://")):
            raise ValueError("VAPID subject must be a mailto: or https:// contact URI")
        self._private_key: ec.EllipticCurvePrivateKey = loaded_private_key
        self._transport = transport or UrlLibTransport()

    def send(
        self, notification: Notification, connection: Connection[tuple[object, ...]]
    ) -> ProviderReceipt:
        """Deliver encrypted push payloads to all active member subscriptions."""
        rows = connection.execute(
            """SELECT endpoint, p256dh_key, auth_secret FROM app.push_subscriptions
               WHERE member_id = %s ORDER BY id""",
            (notification.member_id,),
        ).fetchall()
        if not rows:
            return ProviderReceipt("failed", error_code="push_subscription_missing")
        payload = json.dumps(
            {"title": "SureSight", "body": notification.body}, separators=(",", ":")
        ).encode("utf-8")
        failures = 0
        for endpoint, p256dh_key, auth_secret in rows:
            if not all(isinstance(value, str) for value in (endpoint, p256dh_key, auth_secret)):
                raise RuntimeError("Stored push subscription has invalid fields")
            if not isinstance(endpoint, str):
                raise RuntimeError("Stored push endpoint is invalid")
            if not isinstance(p256dh_key, str):
                raise RuntimeError("Stored push public key is invalid")
            if not isinstance(auth_secret, str):
                raise RuntimeError("Stored push auth secret is invalid")
            try:
                encrypted = _encrypt_payload(
                    payload,
                    _decode_urlsafe(p256dh_key),
                    _decode_urlsafe(auth_secret),
                )
                origin = _endpoint_origin(endpoint)
                authorization = _vapid_authorization(
                    self._private_key, self._public_key, self._subject, origin
                )
                self._transport.post(
                    endpoint,
                    {
                        "Authorization": authorization,
                        "Content-Encoding": "aes128gcm",
                        "Content-Type": "application/octet-stream",
                        "TTL": "60",
                    },
                    encrypted,
                )
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError):
                failures += 1
                continue
        if failures == len(rows):
            return ProviderReceipt("failed", error_code="web_push_failed")
        return ProviderReceipt("sent")

    def status(self, provider_message_id: str) -> ProviderReceipt:
        """Avoid resubmission because push services do not expose a shared status API."""
        if not provider_message_id:
            raise ValueError("provider_message_id is required")
        return ProviderReceipt("failed", error_code="unknown_outcome")


def _encrypt_payload(payload: bytes, user_public: bytes, auth_secret: bytes) -> bytes:
    if len(user_public) != _P256_POINT_LENGTH or len(auth_secret) != 16:
        raise ValueError("Push subscription key material has an invalid length")
    user_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), user_public)
    local_key = ec.generate_private_key(ec.SECP256R1())
    local_public = local_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    shared_secret = local_key.exchange(ec.ECDH(), user_key)
    auth_prk = hmac.new(auth_secret, shared_secret, hashlib.sha256).digest()
    key_info = b"WebPush: info\x00" + user_public + local_public
    input_key_material = _hkdf_expand(auth_prk, key_info, 32)
    salt = secrets.token_bytes(16)
    salt_prk = hmac.new(salt, input_key_material, hashlib.sha256).digest()
    content_key = _hkdf_expand(salt_prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf_expand(salt_prk, b"Content-Encoding: nonce\x00", 12)
    ciphertext = AESGCM(content_key).encrypt(nonce, payload + b"\x02", None)
    return (
        salt
        + _RECORD_SIZE.to_bytes(4, "big")
        + bytes([len(local_public)])
        + local_public
        + ciphertext
    )


def _vapid_authorization(
    private_key: ec.EllipticCurvePrivateKey,
    public_key: str,
    subject: str,
    audience: str,
) -> str:
    header = _base64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")))
    claims = _base64url(
        json.dumps(
            {"aud": audience, "exp": int(time.time()) + 12 * 60 * 60, "sub": subject},
            separators=(",", ":"),
        )
    )
    signing_input = f"{header}.{claims}".encode("ascii")
    der_signature = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r_value, s_value = decode_dss_signature(der_signature)
    signature = r_value.to_bytes(32, "big") + s_value.to_bytes(32, "big")
    token = f"{signing_input.decode('ascii')}.{_base64url(signature)}"
    return f"vapid t={token}, k={public_key}"


def _endpoint_origin(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or parsed.hostname is None or parsed.username is not None:
        raise ValueError("Push endpoint must be an HTTPS URL without user information")
    return f"https://{parsed.netloc}"


def _decode_urlsafe(value: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError as error:
        raise ValueError("Push subscription key is not valid base64url") from error


def _base64url(value: bytes | str) -> str:
    payload = value.encode("utf-8") if isinstance(value, str) else value
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    output = b""
    previous = b""
    counter = 1
    while len(output) < length:
        previous = hmac.new(prk, previous + info + bytes([counter]), hashlib.sha256).digest()
        output += previous
        counter += 1
    return output[:length]
