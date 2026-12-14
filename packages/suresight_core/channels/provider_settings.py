"""Explicit configuration for outbound notification providers."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DeliveryProviderSettings(BaseSettings):
    """Load optional provider credentials without substituting fake providers."""

    model_config = SettingsConfigDict(populate_by_name=True)

    environment: Literal["local", "development", "staging", "production"] = Field(
        validation_alias=AliasChoices("SURESIGHT_ENVIRONMENT", "SURESIGHT_ENV")
    )
    email_provider: Literal["resend", "ses"] | None = Field(
        default=None,
        validation_alias=AliasChoices("EMAIL_PROVIDER", "SURESIGHT_EMAIL_PROVIDER"),
    )
    resend_api_key: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_RESEND_API_KEY"
    )
    resend_from: str | None = Field(default=None, validation_alias="SURESIGHT_RESEND_FROM")
    resend_webhook_secret: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_RESEND_WEBHOOK_SECRET"
    )
    vapid_public_key: str | None = Field(
        default=None, validation_alias="SURESIGHT_VAPID_PUBLIC_KEY"
    )
    vapid_private_key_pem: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_VAPID_PRIVATE_KEY_PEM"
    )
    vapid_subject: str | None = Field(default=None, validation_alias="SURESIGHT_VAPID_SUBJECT")

    @classmethod
    def load(cls) -> DeliveryProviderSettings:
        """Load provider settings once at the service boundary."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.

    @model_validator(mode="after")
    def validate_configured_provider(self) -> DeliveryProviderSettings:
        """Reject a selected adapter whose required configuration is incomplete."""
        if self.email_provider == "resend" and (
            self.resend_api_key is None or self.resend_from is None
        ):
            raise ValueError("EMAIL_PROVIDER=resend requires the API key and sender address")
        if self.email_provider == "ses":
            raise ValueError("EMAIL_PROVIDER=ses is not implemented; select resend")
        vapid_parts = (self.vapid_public_key, self.vapid_private_key_pem, self.vapid_subject)
        if any(part is not None for part in vapid_parts) and not all(
            part is not None for part in vapid_parts
        ):
            raise ValueError("VAPID requires public key, private key PEM, and subject")
        return self
