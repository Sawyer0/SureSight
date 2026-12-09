"""MCP service configuration loaded from the process environment."""

from __future__ import annotations

import base64
import binascii

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.ring.crypto import TokenKeyring


class Settings(BaseSettings):
    """Required database and health-listener settings for MCP."""

    model_config = SettingsConfigDict(
        env_prefix="SURESIGHT_MCP_",
        populate_by_name=True,
    )

    database_url: str = Field()
    write_database_url: str = Field()
    app_alembic_head: str = Field()
    app_origin: str = Field()
    session_signing_key: SecretStr
    invitation_token_encryption_keys: dict[int, SecretStr] = Field(
        validation_alias=AliasChoices(
            "SURESIGHT_RING_TOKEN_ENCRYPTION_KEYS",
            "SURESIGHT_MCP_INVITATION_TOKEN_ENCRYPTION_KEYS",
        )
    )
    invitation_current_key_version: int = Field(
        validation_alias=AliasChoices(
            "SURESIGHT_RING_CURRENT_KEY_VERSION",
            "SURESIGHT_MCP_INVITATION_CURRENT_KEY_VERSION",
        )
    )
    token_issuer: str = "suresight-host"
    token_audience: str = "suresight-mcp"
    health_host: str = "0.0.0.0"
    health_port: int = 8080

    @field_validator("session_signing_key")
    @classmethod
    def validate_session_signing_key(cls, value: SecretStr) -> SecretStr:
        """Require a strong configured key for HMAC-SHA256 session tokens."""
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_MCP_SESSION_SIGNING_KEY must contain 32 bytes")
        return value

    @property
    def invitation_keyring(self) -> TokenKeyring:
        """Build the invitation envelope keyring from the configured Ring keys."""
        keys: dict[int, bytes] = {}
        for version, secret in self.invitation_token_encryption_keys.items():
            try:
                keys[version] = base64.b64decode(
                    secret.get_secret_value(),
                    validate=True,
                )
            except (binascii.Error, ValueError) as error:
                raise ValueError(
                    f"The configured Ring token key version {version} is not valid base64"
                ) from error
        return TokenKeyring(
            current_version=self.invitation_current_key_version,
            keys=keys,
        )

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required MCP settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
