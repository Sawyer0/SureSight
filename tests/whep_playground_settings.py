"""Required runtime configuration for the manual Ring Playground smoke check."""

from __future__ import annotations

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class WhepPlaygroundSettings(BaseSettings):
    """Load the temporary virtual device and token without exposing either value."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_WHEP_SMOKE_")

    access_token: SecretStr = Field(
        validation_alias=AliasChoices(
            "SURESIGHT_WHEP_SMOKE_ACCESS_TOKEN",
            "SURESIGHT_RING_DEVELOPER_ACCESS_TOKEN",
        )
    )
    device_id: str
    api_base_url: str = "https://api.amazonvision.com"
    ice_server_url: str | None = "stun:stun.l.google.com:19302"

    @classmethod
    def load(cls) -> WhepPlaygroundSettings:
        """Require explicit smoke-test credentials from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads environment fields.
