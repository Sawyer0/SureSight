"""Delete all object versions for one home from its S3 prefix."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, cast
from uuid import UUID

import boto3  # pyright: ignore[reportMissingTypeStubs]  # S3PurgeClient owns the typed boundary.


class S3PurgeClient(Protocol):
    """Subset of S3 operations needed to remove all stored media versions."""

    def get_bucket_versioning(self, *, Bucket: str) -> Mapping[str, object]:
        """Return versioning state for the configured media bucket."""
        ...

    def list_object_versions(
        self,
        *,
        Bucket: str,
        Prefix: str,
        KeyMarker: str | None = None,
        VersionIdMarker: str | None = None,
    ) -> Mapping[str, object]:
        """List object versions and deletion markers for one prefix."""
        ...

    def list_objects_v2(
        self,
        *,
        Bucket: str,
        Prefix: str,
        ContinuationToken: str | None = None,
    ) -> Mapping[str, object]:
        """List objects for an unversioned bucket."""
        ...

    def delete_objects(self, *, Bucket: str, Delete: dict[str, object]) -> Mapping[str, object]:
        """Delete object keys or explicit versions."""
        ...


class S3AccountMediaPurger:
    """Use configured AWS credentials to remove a home-scoped object prefix."""

    def __init__(self, bucket: str, region: str, client: S3PurgeClient | None = None) -> None:
        if not bucket:
            raise ValueError("SURESIGHT_API_MEDIA_S3_BUCKET is required")
        if not region:
            raise ValueError("SURESIGHT_API_AWS_REGION is required")
        self._bucket = bucket
        self._client = client if client is not None else _configured_client(region)

    def purge_home(self, home_id: UUID) -> int:
        """Delete every key version below the stable home media prefix."""
        prefix = f"homes/{home_id}/"
        versioning = self._client.get_bucket_versioning(Bucket=self._bucket)
        if versioning.get("Status") in {"Enabled", "Suspended"}:
            return self._delete_versions(prefix)
        return self._delete_current_objects(prefix)

    def _delete_versions(self, prefix: str) -> int:
        removed = 0
        key_marker: str | None = None
        version_marker: str | None = None
        while True:
            markers: dict[str, str] = {}
            if key_marker is not None:
                markers["KeyMarker"] = key_marker
            if version_marker is not None:
                markers["VersionIdMarker"] = version_marker
            page = self._client.list_object_versions(Bucket=self._bucket, Prefix=prefix, **markers)
            objects = _version_objects(page)
            removed += self._delete_batch(objects)
            if page.get("IsTruncated") is not True:
                return removed
            key_marker = _required_marker(page, "NextKeyMarker")
            version_marker = _required_marker(page, "NextVersionIdMarker")

    def _delete_current_objects(self, prefix: str) -> int:
        removed = 0
        continuation: str | None = None
        while True:
            tokens = {"ContinuationToken": continuation} if continuation is not None else {}
            page = self._client.list_objects_v2(Bucket=self._bucket, Prefix=prefix, **tokens)
            objects = _current_objects(page)
            removed += self._delete_batch(objects)
            if page.get("IsTruncated") is not True:
                return removed
            continuation = _required_marker(page, "NextContinuationToken")

    def _delete_batch(self, objects: list[dict[str, str]]) -> int:
        if not objects:
            return 0
        for start in range(0, len(objects), 1000):
            batch = objects[start : start + 1000]
            response = self._client.delete_objects(
                Bucket=self._bucket,
                Delete={"Objects": batch, "Quiet": True},
            )
            errors = response.get("Errors")
            if errors:
                raise RuntimeError("S3 did not confirm every account media deletion")
        return len(objects)


def _version_objects(page: Mapping[str, object]) -> list[dict[str, str]]:
    keys: list[dict[str, str]] = []
    for property_name in ("Versions", "DeleteMarkers"):
        values: object = page.get(property_name, [])
        if not isinstance(values, list):
            raise RuntimeError("S3 returned an invalid object version page")
        items = cast(list[object], values)
        for item in items:
            if not isinstance(item, dict):
                raise RuntimeError("S3 returned an invalid object version")
            fields = cast(Mapping[str, object], item)
            key, version_id = fields.get("Key"), fields.get("VersionId")
            if not isinstance(key, str) or not isinstance(version_id, str):
                raise RuntimeError("S3 object version is missing its key or version ID")
            keys.append({"Key": key, "VersionId": version_id})
    return keys


def _current_objects(page: Mapping[str, object]) -> list[dict[str, str]]:
    values: object = page.get("Contents", [])
    if not isinstance(values, list):
        raise RuntimeError("S3 returned an invalid object listing")
    keys: list[dict[str, str]] = []
    items = cast(list[object], values)
    for item in items:
        if not isinstance(item, dict):
            raise RuntimeError("S3 object listing contains an invalid key")
        fields = cast(Mapping[str, object], item)
        key = fields.get("Key")
        if not isinstance(key, str):
            raise RuntimeError("S3 object listing contains an invalid key")
        keys.append({"Key": key})
    return keys


def _required_marker(page: Mapping[str, object], name: str) -> str:
    marker = page.get(name)
    if not isinstance(marker, str) or not marker:
        raise RuntimeError(f"S3 returned a truncated page without {name}")
    return marker


def _configured_client(region: str) -> S3PurgeClient:
    client: object = boto3.client(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        "s3", region_name=region
    )
    return cast(S3PurgeClient, client)
