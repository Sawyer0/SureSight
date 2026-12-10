"""Signed live-view ticket boundaries."""

from uuid import uuid4

import pytest

from suresight_core.authz.live_view_tokens import (
    LIVE_VIEW_TICKET_TTL_SECONDS,
    LiveViewTokenError,
    mint_live_view_ticket,
    verify_live_view_ticket,
)

_KEY = b"live-view-signing-key-for-unit-tests"


def test_live_view_ticket_round_trip_binds_member_role_home_and_camera() -> None:
    user_id, member_id, home_id, camera_id = (uuid4() for _ in range(4))
    token, issued = mint_live_view_ticket(
        signing_key=_KEY,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        camera_id=camera_id,
        role="circle_member",
        snapshot_url="https://suresight-media.s3.us-east-1.amazonaws.com/frame.jpg?signature=abc",
        now=1_800_000_000,
    )

    verified = verify_live_view_ticket(token, _KEY, now=1_800_000_001)

    assert verified == issued
    assert verified.user_id == user_id
    assert verified.member_id == member_id
    assert verified.home_id == home_id
    assert verified.camera_id == camera_id
    assert verified.role == "circle_member"
    assert (
        verified.snapshot_url
        == "https://suresight-media.s3.us-east-1.amazonaws.com/frame.jpg?signature=abc"
    )
    assert verified.exp - verified.iat == LIVE_VIEW_TICKET_TTL_SECONDS


def test_live_view_ticket_rejects_expiry_and_tampering() -> None:
    token, claims = mint_live_view_ticket(
        signing_key=_KEY,
        user_id=uuid4(),
        member_id=uuid4(),
        home_id=uuid4(),
        camera_id=uuid4(),
        role="holder",
        now=1_800_000_000,
    )
    altered = f"{token[:-1]}{'A' if token[-1] != 'A' else 'B'}"

    with pytest.raises(LiveViewTokenError):
        verify_live_view_ticket(token, _KEY, now=claims.exp)
    with pytest.raises(LiveViewTokenError):
        verify_live_view_ticket(altered, _KEY, now=claims.iat + 1)


def test_live_view_ticket_rejects_weak_signing_key() -> None:
    with pytest.raises(ValueError, match="at least 32 bytes"):
        verify_live_view_ticket("malformed", b"short")


def test_live_view_ticket_rejects_non_ascii_token_segments() -> None:
    with pytest.raises(LiveViewTokenError):
        verify_live_view_ticket("é.eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.sig", _KEY)


@pytest.mark.parametrize(
    "snapshot_url",
    [
        "http://suresight-media.s3.us-east-1.amazonaws.com/frame.jpg",
        "https://attacker.example/frame.jpg",
        "https://user:pass@suresight-media.s3.us-east-1.amazonaws.com/frame.jpg",
    ],
)
def test_live_view_ticket_rejects_untrusted_snapshot_origins(snapshot_url: str) -> None:
    with pytest.raises(LiveViewTokenError, match="snapshot URL is invalid"):
        mint_live_view_ticket(
            signing_key=_KEY,
            user_id=uuid4(),
            member_id=uuid4(),
            home_id=uuid4(),
            camera_id=uuid4(),
            role="holder",
            snapshot_url=snapshot_url,
            now=1_800_000_000,
        )
