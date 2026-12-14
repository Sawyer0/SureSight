"""Signed live-view ticket boundaries."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from support_keys import SureSightTestKeys
from suresight_core.authz.live_view_tokens import (
    LIVE_VIEW_TICKET_TTL_SECONDS,
    LiveViewTokenError,
    mint_live_view_ticket,
    verify_live_view_ticket,
)


def test_live_view_ticket_round_trip_binds_member_role_home_and_camera(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    user_id, member_id, home_id, camera_id = (uuid4() for _ in range(4))
    token, issued = mint_live_view_ticket(
        signing_key=suresight_test_keys.raw("live-view-ticket"),
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        camera_id=camera_id,
        role="holder",
        is_person_at_home=True,
        snapshot_url="https://suresight-media.s3.us-east-1.amazonaws.com/frame.jpg?signature=abc",
        now=1_800_000_000,
    )

    verified = verify_live_view_ticket(
        token, suresight_test_keys.raw("live-view-ticket"), now=1_800_000_001
    )

    assert verified == issued
    assert verified.user_id == user_id
    assert verified.member_id == member_id
    assert verified.home_id == home_id
    assert verified.camera_id == camera_id
    assert verified.role == "holder"
    assert verified.is_person_at_home is True
    assert (
        verified.snapshot_url
        == "https://suresight-media.s3.us-east-1.amazonaws.com/frame.jpg?signature=abc"
    )
    assert verified.exp - verified.iat == LIVE_VIEW_TICKET_TTL_SECONDS


def test_live_view_ticket_rejects_expiry_and_tampering(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    token, claims = mint_live_view_ticket(
        signing_key=suresight_test_keys.raw("live-view-ticket"),
        user_id=uuid4(),
        member_id=uuid4(),
        home_id=uuid4(),
        camera_id=uuid4(),
        role="holder",
        is_person_at_home=False,
        now=1_800_000_000,
    )
    altered = f"{token[:-1]}{'A' if token[-1] != 'A' else 'B'}"

    with pytest.raises(LiveViewTokenError):
        verify_live_view_ticket(token, suresight_test_keys.raw("live-view-ticket"), now=claims.exp)
    with pytest.raises(LiveViewTokenError):
        verify_live_view_ticket(
            altered, suresight_test_keys.raw("live-view-ticket"), now=claims.iat + 1
        )


def test_live_view_ticket_rejects_weak_signing_key() -> None:
    with pytest.raises(ValueError, match="at least 32 bytes"):
        verify_live_view_ticket("malformed", b"short")


@pytest.mark.parametrize("role", ["manager", "circle_member"])
def test_live_view_ticket_rejects_legacy_roles(
    suresight_test_keys: SureSightTestKeys,
    role: str,
) -> None:
    with pytest.raises(ValidationError):
        mint_live_view_ticket(
            signing_key=suresight_test_keys.raw("live-view-ticket"),
            user_id=uuid4(),
            member_id=uuid4(),
            home_id=uuid4(),
            camera_id=uuid4(),
            role=role,  # type: ignore[arg-type]
            is_person_at_home=True,
            now=1_800_000_000,
        )


def test_live_view_ticket_rejects_non_ascii_token_segments(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    with pytest.raises(LiveViewTokenError):
        verify_live_view_ticket(
            "é.eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.sig",
            suresight_test_keys.raw("live-view-ticket"),
        )


@pytest.mark.parametrize(
    "snapshot_url",
    [
        "http://suresight-media.s3.us-east-1.amazonaws.com/frame.jpg",
        "https://attacker.example/frame.jpg",
        "https://user:pass@suresight-media.s3.us-east-1.amazonaws.com/frame.jpg",
    ],
)
def test_live_view_ticket_rejects_untrusted_snapshot_origins(
    snapshot_url: str, suresight_test_keys: SureSightTestKeys
) -> None:
    with pytest.raises(LiveViewTokenError, match="snapshot URL is invalid"):
        mint_live_view_ticket(
            signing_key=suresight_test_keys.raw("live-view-ticket"),
            user_id=uuid4(),
            member_id=uuid4(),
            home_id=uuid4(),
            camera_id=uuid4(),
            role="holder",
            is_person_at_home=False,
            snapshot_url=snapshot_url,
            now=1_800_000_000,
        )
