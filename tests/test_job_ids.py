from __future__ import annotations

import pytest

from suresight_core.jobs.ids import derive_ulid, new_ulid, require_ulid


def test_derive_ulid_is_valid_stable_and_namespaced() -> None:
    request_id = new_ulid()

    first = derive_ulid(request_id, "watch_answer")

    assert require_ulid(first) == first
    assert derive_ulid(request_id, "watch_answer") == first
    assert derive_ulid(request_id, "another_event") != first


def test_derive_ulid_requires_valid_input_and_namespace() -> None:
    with pytest.raises(ValueError, match="request_id"):
        derive_ulid("invalid", "watch_answer")
    with pytest.raises(ValueError, match="namespace"):
        derive_ulid(new_ulid(), "")
