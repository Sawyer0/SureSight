"""Ring OAuth and token-encryption settings loaded at service startup."""

from __future__ import annotations

from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.ring.crypto import TokenKeyring
from suresight_core.ring.keyrings import keyring_from_base64

DEFAULT_RING_TOKEN_ENDPOINT = "https://oauth.ring.com/oauth/token"
DEFAULT_RING_API_BASE_URL = "https://api.amazonvision.com"


class RingSettings(BaseSettings):
    """Required Ring OAuth client, request identity, and versioned encryption keys."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_RING_", env_ignore_empty=True)

    oauth_client_id: SecretStr
    oauth_client_secret: SecretStr
    appstore_hmac_key: SecretStr
    webhook_signing_key: SecretStr
    app_name: str
    app_version: str
    hardware_id: UUID
    token_encryption_keys: dict[int, SecretStr]
    current_key_version: int
    token_endpoint_url: str = DEFAULT_RING_TOKEN_ENDPOINT
    refresh_timeout_seconds: int = Field(default=10, gt=0, le=60)
    api_base_url: str = DEFAULT_RING_API_BASE_URL
    static_egress_proxy_url: SecretStr | None = None
    api_timeout_seconds: int = Field(default=15, gt=0, le=60)
    api_max_attempts: int = Field(default=3, ge=1, le=5)
    api_retry_base_seconds: float = Field(default=0.2, gt=0, le=5)
    api_retry_max_seconds: float = Field(default=2.0, gt=0, le=10)

    @field_validator("api_base_url")
    @classmethod
    def validate_api_base_url(cls, value: str) -> str:
        """Require HTTPS, allowing plain HTTP only for local loopback fixtures."""
        parsed = urlsplit(value)
        local_http = parsed.scheme == "http" and parsed.hostname in {
            "127.0.0.1",
            "::1",
            "localhost",
        }
        if parsed.scheme != "https" and not local_http:
            raise ValueError("Ring API base URL must use HTTPS outside loopback tests")
        if parsed.hostname is None:
            raise ValueError("Ring API base URL must include a hostname")
        return value.rstrip("/")

    @field_validator("token_endpoint_url")
    @classmethod
    def validate_token_endpoint_url(cls, value: str) -> str:
        """Require encrypted OAuth transport outside loopback test fixtures."""
        parsed = urlsplit(value)
        local_http = parsed.scheme == "http" and parsed.hostname in {
            "127.0.0.1",
            "::1",
            "localhost",
        }
        if parsed.scheme != "https" and not local_http:
            raise ValueError("Ring token endpoint URL must use HTTPS outside loopback tests")
        if parsed.hostname is None:
            raise ValueError("Ring token endpoint URL must include a hostname")
        return value

    @field_validator("static_egress_proxy_url")
    @classmethod
    def validate_static_egress_proxy_url(cls, value: SecretStr | None) -> SecretStr | None:
        """Accept only HTTPS proxy endpoints for static-egress routing."""
        if value is not None and not value.get_secret_value().startswith("https://"):
            raise ValueError("Ring static egress proxy URL must use HTTPS")
        return value

    @model_validator(mode="after")
    def validate_retry_window(self) -> RingSettings:
        """Keep exponential retry delays within a configured finite bound."""
        if self.api_retry_max_seconds < self.api_retry_base_seconds:
            raise ValueError("Ring API maximum retry delay must be >= base retry delay")
        return self

    @field_validator("appstore_hmac_key")
    @classmethod
    def validate_appstore_hmac_key(cls, value: SecretStr) -> SecretStr:
        """Require a strong Ring-provisioned HMAC key without exposing its value."""
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_RING_APPSTORE_HMAC_KEY must contain 32 bytes")
        return value

    @field_validator("webhook_signing_key")
    @classmethod
    def validate_webhook_signing_key(cls, value: SecretStr) -> SecretStr:
        """Require Ring's independent webhook HMAC key without exposing it."""
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_RING_WEBHOOK_SIGNING_KEY must contain 32 bytes")
        return value

    @classmethod
    def load(cls) -> RingSettings:
        """Load and validate all required Ring settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.

    @property
    def token_keyring(self) -> TokenKeyring:
        """Decode configured base64 keys into an immutable token keyring."""
        return keyring_from_base64(
            self.current_key_version,
            {
                version: secret.get_secret_value()
                for version, secret in self.token_encryption_keys.items()
            },
        )
