"""Configured adapters shared by the MCP camera tools."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol, cast
from uuid import UUID

import boto3  # pyright: ignore[reportMissingTypeStubs]
import httpx
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.database import ToolDatabasePools

from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.capture_contracts import FrameSource
from suresight_core.vision.media_store import MediaStore, S3MediaClient
from suresight_core.vision.settings import VisionSettings


class FrameSourceFactory(Protocol):
    """Build a Ring media source for one home and signed request."""

    def __call__(
        self,
        pools: ToolDatabasePools,
        ring_link_id: UUID,
        request_id: str,
    ) -> FrameSource: ...


class MediaStoreFactory(Protocol):
    """Build a delivery-only media store for the configured bucket."""

    def __call__(self, settings: VisionSettings) -> MediaStore: ...


def _empty_providers() -> Mapping[Channel, NotificationProvider]:
    """Return a fresh empty notification adapter registry."""
    return {}


@dataclass(frozen=True)
class CameraToolRuntime:
    """Validated camera settings and injected external-service adapters."""

    vision_settings: VisionSettings
    ring_settings: RingSettings | None
    app_origin: str | None = None
    app_env: str = "production"
    billing_staging_override: bool = False
    live_view_signing_key: bytes | None = None
    notification_providers: Mapping[Channel, NotificationProvider] = field(
        default_factory=_empty_providers
    )
    delivery_metrics: DeliveryMetrics = field(default_factory=DeliveryMetrics)
    frame_source_factory: FrameSourceFactory | None = None
    media_store_factory: MediaStoreFactory | None = None
    s3_client: S3MediaClient | None = None
    whep_http_client: httpx.AsyncClient | None = None

    def media_store(self) -> MediaStore:
        """Build configured S3 storage or fail with its missing dependency."""
        if self.media_store_factory is not None:
            return self.media_store_factory(self.vision_settings)
        bucket = self.vision_settings.media_s3_bucket
        region = self.vision_settings.aws_region
        if bucket is None:
            raise ValueError("SURESIGHT_VISION_MEDIA_S3_BUCKET is required for media delivery")
        client = self.s3_client
        if client is None:
            if region is None:
                raise ValueError("SURESIGHT_VISION_AWS_REGION is required for S3 media delivery")
            client = cast(
                S3MediaClient,
                boto3.client("s3", region_name=region),  # pyright: ignore[reportUnknownMemberType]
            )
        return MediaStore(
            client,
            bucket,
            url_ttl_seconds=self.vision_settings.media_url_ttl_seconds,
            retention_days=self.vision_settings.media_retention_days,
        )


def read_write_pools(value: object) -> ToolDatabasePools | None:
    """Return the process-owned read/write pool group from verified context state."""
    return value if isinstance(value, ToolDatabasePools) else None


def connection_pool(
    value: object,
) -> ConnectionPool[Connection[tuple[object, ...]]] | None:
    """Return a pool only when FastMCP supplied one through verified context state."""
    return (
        cast(ConnectionPool[Connection[tuple[object, ...]]], value)
        if isinstance(value, ConnectionPool)
        else None
    )
