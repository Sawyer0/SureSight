"""Ring OAuth and token-encryption settings loaded at service startup."""

from __future__ import annotations

import base64
import binascii
from uuid import UUID

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.ring.crypto import TokenKeyring

DEFAULT_RING_TOKEN_ENDPOINT = "https://oauth.ring.com/oauth/token"


class RingSettings(BaseSettings):
    """Required Ring OAuth client, request identity, and versioned encryption keys."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_RING_")

    oauth_client_id: SecretStr
    app_name: str
    app_version: str
    hardware_id: UUID
    token_encryption_keys: dict[int, SecretStr]
    current_key_version: int
    token_endpoint_url: str = DEFAULT_RING_TOKEN_ENDPOINT
    refresh_timeout_seconds: int = 10

    @classmethod
    def load(cls) -> RingSettings:
        """Load and validate all required Ring settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.

    @property
    def token_keyring(self) -> TokenKeyring:
        """Decode configured base64 keys into an immutable token keyring."""
        keys: dict[int, bytes] = {}
        for version, secret in self.token_encryption_keys.items():
            try:
                keys[version] = base64.b64decode(
                    secret.get_secret_value(),
                    validate=True,
                )
            except (binascii.Error, ValueError) as error:
                raise ValueError(
                    f"The configured Ring token key version {version} is not valid base64"
                ) from error
        return TokenKeyring(current_version=self.current_key_version, keys=keys)
