"""Unit tests for Ring account identifier masking."""

from __future__ import annotations

import pytest

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.link_claims import mask_account_identifier

pytestmark = ring_behavior_suite(RingVerificationTag.DOC_VERIFIED)


@pytest.mark.parametrize(
    ("email", "masked"),
    [
        ("alice@example.test", "a***@example.test"),
        ("a@example.test", "a***@example.test"),
    ],
)
def test_mask_account_identifier_keeps_domain_and_masks_local_part(email: str, masked: str) -> None:
    """OpenSpec ring-account-linking: mask partner identifiers per Ring contract."""
    assert mask_account_identifier(email) == masked


@pytest.mark.parametrize("email", ["", "@example.test", "user@", "user@@example.test"])
def test_mask_account_identifier_rejects_invalid_email(email: str) -> None:
    """OpenSpec ring-account-linking: reject malformed server-side account identifiers."""
    with pytest.raises(ValueError, match="Partner account email is invalid"):
        mask_account_identifier(email)
