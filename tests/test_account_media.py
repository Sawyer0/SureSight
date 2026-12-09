"""S3 account media deletion contracts using botocore's Stubber."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, cast
from uuid import UUID

import boto3  # pyright: ignore[reportMissingTypeStubs]  # Real S3 calls stay behind Stubber.
import pytest
from botocore import UNSIGNED  # pyright: ignore[reportMissingTypeStubs]
from botocore.config import Config  # pyright: ignore[reportMissingTypeStubs]
from botocore.stub import Stubber  # pyright: ignore[reportMissingTypeStubs]
from services.api.account_media import S3AccountMediaPurger, S3PurgeClient


class S3Stubber(Protocol):
    """Typed subset of botocore Stubber used by these deterministic tests."""

    def add_response(
        self,
        method: str,
        service_response: Mapping[str, object],
        expected_params: Mapping[str, object],
    ) -> None: ...

    def assert_no_pending_responses(self) -> None: ...

    def __enter__(self) -> S3Stubber: ...

    def __exit__(self, *args: object) -> None: ...


def stubbed_s3_client() -> tuple[S3PurgeClient, S3Stubber]:
    raw_client: object = boto3.client(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        "s3",
        region_name="us-east-1",
        config=Config(signature_version=UNSIGNED),  # pyright: ignore[reportUnknownMemberType]
    )
    typed_client = cast(S3PurgeClient, raw_client)
    typed_stubber = cast(
        S3Stubber,
        Stubber(raw_client),  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    )
    return typed_client, typed_stubber


def test_purger_deletes_all_versions_and_delete_markers() -> None:
    client, stubber = stubbed_s3_client()
    home_id = UUID("00000000-0000-4000-8000-000000000001")
    bucket = "suresight-test-media"
    prefix = f"homes/{home_id}/"
    with stubber:
        stubber.add_response(
            "get_bucket_versioning",
            {"Status": "Enabled"},
            {"Bucket": bucket},
        )
        stubber.add_response(
            "list_object_versions",
            {
                "Versions": [{"Key": f"{prefix}photo.jpg", "VersionId": "v1"}],
                "DeleteMarkers": [{"Key": f"{prefix}photo.jpg", "VersionId": "d1"}],
                "IsTruncated": False,
            },
            {"Bucket": bucket, "Prefix": prefix},
        )
        stubber.add_response(
            "delete_objects",
            {},
            {
                "Bucket": bucket,
                "Delete": {
                    "Objects": [
                        {"Key": f"{prefix}photo.jpg", "VersionId": "v1"},
                        {"Key": f"{prefix}photo.jpg", "VersionId": "d1"},
                    ],
                    "Quiet": True,
                },
            },
        )
        count = S3AccountMediaPurger(bucket, "us-east-1", client).purge_home(home_id)
    assert count == 2
    stubber.assert_no_pending_responses()


def test_purger_continues_through_every_version_page() -> None:
    client, stubber = stubbed_s3_client()
    home_id = UUID("00000000-0000-4000-8000-000000000007")
    bucket = "suresight-test-media"
    prefix = f"homes/{home_id}/"
    with stubber:
        stubber.add_response("get_bucket_versioning", {"Status": "Enabled"}, {"Bucket": bucket})
        stubber.add_response(
            "list_object_versions",
            {
                "Versions": [{"Key": f"{prefix}photo.jpg", "VersionId": "v2"}],
                "IsTruncated": True,
                "NextKeyMarker": f"{prefix}photo.jpg",
                "NextVersionIdMarker": "v2",
            },
            {"Bucket": bucket, "Prefix": prefix},
        )
        stubber.add_response(
            "delete_objects",
            {},
            {
                "Bucket": bucket,
                "Delete": {
                    "Objects": [{"Key": f"{prefix}photo.jpg", "VersionId": "v2"}],
                    "Quiet": True,
                },
            },
        )
        stubber.add_response(
            "list_object_versions",
            {
                "Versions": [{"Key": f"{prefix}photo.jpg", "VersionId": "v1"}],
                "DeleteMarkers": [{"Key": f"{prefix}photo.jpg", "VersionId": "d1"}],
                "IsTruncated": False,
            },
            {
                "Bucket": bucket,
                "Prefix": prefix,
                "KeyMarker": f"{prefix}photo.jpg",
                "VersionIdMarker": "v2",
            },
        )
        stubber.add_response(
            "delete_objects",
            {},
            {
                "Bucket": bucket,
                "Delete": {
                    "Objects": [
                        {"Key": f"{prefix}photo.jpg", "VersionId": "v1"},
                        {"Key": f"{prefix}photo.jpg", "VersionId": "d1"},
                    ],
                    "Quiet": True,
                },
            },
        )
        count = S3AccountMediaPurger(bucket, "us-east-1", client).purge_home(home_id)
    assert count == 3
    stubber.assert_no_pending_responses()


def test_purger_deletes_current_keys_for_unversioned_bucket() -> None:
    client, stubber = stubbed_s3_client()
    home_id = UUID("00000000-0000-4000-8000-000000000002")
    bucket = "suresight-test-media"
    prefix = f"homes/{home_id}/"
    with stubber:
        stubber.add_response("get_bucket_versioning", {}, {"Bucket": bucket})
        stubber.add_response(
            "list_objects_v2",
            {"Contents": [{"Key": f"{prefix}snapshot.jpg"}]},
            {"Bucket": bucket, "Prefix": prefix},
        )
        stubber.add_response(
            "delete_objects",
            {},
            {
                "Bucket": bucket,
                "Delete": {
                    "Objects": [{"Key": f"{prefix}snapshot.jpg"}],
                    "Quiet": True,
                },
            },
        )
        count = S3AccountMediaPurger(bucket, "us-east-1", client).purge_home(home_id)
    assert count == 1
    stubber.assert_no_pending_responses()


def test_purger_fails_when_s3_reports_a_delete_error() -> None:
    client, stubber = stubbed_s3_client()
    home_id = UUID("00000000-0000-4000-8000-000000000003")
    bucket = "suresight-test-media"
    prefix = f"homes/{home_id}/"
    with stubber:
        stubber.add_response("get_bucket_versioning", {}, {"Bucket": bucket})
        stubber.add_response(
            "list_objects_v2",
            {"Contents": [{"Key": f"{prefix}snapshot.jpg"}]},
            {"Bucket": bucket, "Prefix": prefix},
        )
        stubber.add_response(
            "delete_objects",
            {
                "Errors": [
                    {
                        "Key": f"{prefix}snapshot.jpg",
                        "Code": "AccessDenied",
                        "Message": "Access denied",
                    }
                ]
            },
            {
                "Bucket": bucket,
                "Delete": {
                    "Objects": [{"Key": f"{prefix}snapshot.jpg"}],
                    "Quiet": True,
                },
            },
        )
        with pytest.raises(RuntimeError, match="did not confirm"):
            S3AccountMediaPurger(bucket, "us-east-1", client).purge_home(home_id)
    stubber.assert_no_pending_responses()
