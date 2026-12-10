"""Vision service configuration loaded once at process startup."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class VisionSettings(BaseSettings):
    """Bedrock and S3 settings for camera frame processing and delivery."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_VISION_")

    bedrock_enabled: bool = False
    bedrock_model_id: str | None = None
    aws_region: str | None = None
    stream_protocol: Literal["rtsps", "whep"] | None = None
    whep_stun_url: str | None = "stun:stun.l.google.com:19302"
    live_transport_verified: bool = False
    media_s3_bucket: str | None = None
    media_url_ttl_seconds: int = Field(default=600, ge=1, le=600)
    media_retention_days: Literal[30] = 30

    @model_validator(mode="after")
    def validate_enabled_bedrock(self) -> VisionSettings:
        """Reject enabled inference without an explicit model and AWS region."""
        if self.bedrock_enabled and (not self.bedrock_model_id or not self.aws_region):
            raise ValueError(
                "SURESIGHT_VISION_BEDROCK_MODEL_ID and SURESIGHT_VISION_AWS_REGION "
                "are required when Bedrock vision is enabled"
            )
        if self.media_s3_bucket is not None and not self.media_s3_bucket.strip():
            raise ValueError("SURESIGHT_VISION_MEDIA_S3_BUCKET cannot be empty")
        return self

    @classmethod
    def load(cls) -> VisionSettings:
        """Load and validate vision settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads env fields.
