"""Delivery-only S3 storage for camera frames and short-lived media links."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict


class S3MediaClient(Protocol):
    """S3 operations used to deliver frame media."""

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        """Write one delivered camera frame to the configured bucket."""
        ...

    def generate_presigned_url(
        self,
        ClientMethod: str,
        *,
        Params: Mapping[str, str],
        ExpiresIn: int,
    ) -> str:
        """Generate a short-lived URL for a stored object."""
        ...


class DeliveredMedia(BaseModel):
    """Reference and expiring URL for a frame that is being delivered."""

    model_config = ConfigDict(frozen=True)

    object_key: str
    url: str
    expires_at: datetime


class MediaStore:
    """Persist frames only through an explicit user-delivery operation."""

    def __init__(
        self,
        client: S3MediaClient,
        bucket: str,
        *,
        url_ttl_seconds: int = 600,
        retention_days: int = 30,
    ) -> None:
        if not bucket.strip():
            raise ValueError("A configured media S3 bucket is required")
        if not 1 <= url_ttl_seconds <= 600:
            raise ValueError("S3 media URL TTL must be between 1 and 600 seconds")
        if retention_days != 30:
            raise ValueError("Delivered camera media must use the 30-day lifecycle policy")
        self._client = client
        self._bucket = bucket
        self._url_ttl_seconds = url_ttl_seconds
        self._retention_days = retention_days

    def store_for_delivery(self, home_id: UUID, frame: bytes) -> DeliveredMedia:
        """Upload a frame for immediate user delivery and return its signed URL."""
        if not frame:
            raise ValueError("Cannot deliver empty camera frame")
        return self.store_media_for_delivery(
            home_id,
            frame,
            content_type="image/jpeg",
            extension="jpg",
        )

    def store_clip_for_delivery(self, home_id: UUID, clip: bytes) -> DeliveredMedia:
        """Upload a requested Ring clip for immediate user delivery."""
        return self.store_media_for_delivery(
            home_id,
            clip,
            content_type="video/mp4",
            extension="mp4",
        )

    def store_media_for_delivery(
        self,
        home_id: UUID,
        media: bytes,
        *,
        content_type: str,
        extension: str,
    ) -> DeliveredMedia:
        """Upload only a media item being delivered and return its signed URL."""
        if not media:
            raise ValueError("Cannot deliver empty camera media")
        allowed_types = {"image/jpeg": "jpg", "video/mp4": "mp4"}
        if allowed_types.get(content_type) != extension:
            raise ValueError("Camera media content type and extension do not match")
        object_key = f"homes/{home_id}/camera-deliveries/{uuid4()}.{extension}"
        self._client.put_object(
            Bucket=self._bucket,
            Key=object_key,
            Body=media,
            ContentType=content_type,
            Tagging=f"retention_days={self._retention_days}",
        )
        url = self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": object_key},
            ExpiresIn=self._url_ttl_seconds,
        )
        if not url:
            raise RuntimeError("S3 returned an empty pre-signed media URL")
        return DeliveredMedia(
            object_key=object_key,
            url=url,
            expires_at=datetime.now(UTC) + timedelta(seconds=self._url_ttl_seconds),
        )
