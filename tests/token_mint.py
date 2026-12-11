"""Safety-guarded helpers for creating short-lived MCP tokens in tests."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.authz.session_tokens import SessionClaims, mint_session_token


class TokenMintSettings(BaseSettings):
    """Explicit environment inputs required before any test token is minted."""

    model_config = SettingsConfigDict(populate_by_name=True)

    app_env: str = Field(validation_alias="APP_ENV")
    database_url_direct: str = Field(validation_alias="DATABASE_URL_DIRECT")
    production_database_host: str = Field(
        validation_alias="SURESIGHT_PRODUCTION_DATABASE_HOST"
    )
    session_signing_key: SecretStr = Field(validation_alias="SURESIGHT_MCP_SESSION_SIGNING_KEY")

    @classmethod
    def load(cls) -> TokenMintSettings:
        """Load required safety inputs and signing key from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.


def validate_token_mint_environment(
    *, app_env: str, database_url_direct: str, production_database_host: str
) -> None:
    """Stop token creation in production or when the direct DB URL targets production."""
    if app_env.strip().lower() == "production":
        raise RuntimeError("Test token minting is disabled when APP_ENV is production")
    if not database_url_direct.strip():
        raise ValueError("DATABASE_URL_DIRECT is required before minting a test token")
    if not production_database_host.strip():
        raise ValueError("SURESIGHT_PRODUCTION_DATABASE_HOST is required for the safety check")
    parsed_url = urlsplit(database_url_direct)
    if parsed_url.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("DATABASE_URL_DIRECT must be a PostgreSQL URL")
    if parsed_url.hostname is None:
        raise ValueError("DATABASE_URL_DIRECT must include a hostname")
    if parsed_url.hostname.casefold() == production_database_host.strip().casefold():
        raise RuntimeError("Test token minting is disabled for the production database host")


def mint_test_token(claims: SessionClaims) -> str:
    """Mint one short-lived session token after checking environment safety inputs."""
    settings = TokenMintSettings.load()
    validate_token_mint_environment(
        app_env=settings.app_env,
        database_url_direct=settings.database_url_direct,
        production_database_host=settings.production_database_host,
    )
    return mint_session_token(claims, settings.session_signing_key.get_secret_value().encode())
