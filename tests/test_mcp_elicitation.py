"""Tests for modern MCP URL-mode approval elicitation results."""

from __future__ import annotations

from typing import cast
from uuid import UUID, uuid4

import pytest
from fastmcp.tools import InputRequiredToolResult
from langchain.mcp.elicitation import _build_responses  # pyright: ignore[reportPrivateUsage]
from mcp.types import ElicitRequest, ElicitRequestURLParams, InputRequiredResult
from services.mcp.elicitation import confirmation_url_result


def test_confirmation_result_uses_2026_url_mode_and_opaque_resume_state() -> None:
    """The client receives a URL request and only an opaque confirmation ID state."""
    confirmation_id = UUID("563f5c42-4ac4-4ea9-91f9-b7104f8823d0")
    elicitation_id = "01J8Y4C3K52KZ7W4Q0K3M4N6T8"

    result = confirmation_url_result(
        confirmation_id,
        elicitation_id=elicitation_id,
        app_origin="https://app.suresight.example/",
        message="Approve the updated check-in schedule.",
    )

    assert isinstance(result, InputRequiredToolResult)
    assert isinstance(result.input_required, InputRequiredResult)
    assert result.input_required.request_state == elicitation_id
    assert result.input_required.input_requests == {
        elicitation_id: ElicitRequest(
            params=ElicitRequestURLParams(
                mode="url",
                message="Approve the updated check-in schedule.",
                url=f"https://app.suresight.example/confirm/{confirmation_id}",
            )
        )
    }
    requests = result.input_required.input_requests
    assert requests is not None
    responses = _build_responses(
        cast(dict[str, ElicitRequest], {elicitation_id: requests[elicitation_id]}),
        {elicitation_id: {"action": "accept"}},
        "change",
    )
    assert tuple(responses) == (elicitation_id,)


def test_confirmation_result_omits_removed_url_elicitation_id_field() -> None:
    """Protocol 2026-07-28 URL requests do not carry the legacy elicitation id."""
    result = confirmation_url_result(
        uuid4(), elicitation_id="opaque-state", app_origin="https://app.suresight.example"
    )
    requests = result.input_required.input_requests
    assert requests is not None
    request = next(iter(requests.values()))
    assert isinstance(request, ElicitRequest)
    assert isinstance(request.params, ElicitRequestURLParams)
    assert "elicitationId" not in request.params.model_dump(by_alias=True, exclude_none=True)


@pytest.mark.parametrize(
    "app_origin",
    (
        "",
        "relative/path",
        "ftp://app.suresight.example",
        "https://user@app.suresight.example",
        "https://app.suresight.example/extra",
        "https://app.suresight.example?next=https://evil.example",
        "https://app.suresight.example#fragment",
        "https://app.suresight.example:invalid",
        " https://app.suresight.example",
    ),
)
def test_confirmation_result_rejects_non_origin_app_urls(app_origin: str) -> None:
    """A caller cannot turn the confirmation URL into an open redirect or bad path."""
    with pytest.raises(ValueError, match="app_origin"):
        confirmation_url_result(uuid4(), elicitation_id="opaque-state", app_origin=app_origin)


def test_confirmation_result_rejects_empty_message_and_non_uuid_state() -> None:
    """Invalid display messages and noncanonical confirmation identifiers fail loudly."""
    with pytest.raises(ValueError, match="message"):
        confirmation_url_result(
            uuid4(),
            elicitation_id="opaque-state",
            app_origin="https://app.suresight.example",
            message=" ",
        )

    with pytest.raises(ValueError, match="confirmation_id"):
        confirmation_url_result(
            "../other", elicitation_id="opaque-state", app_origin="https://app.suresight.example"
        )
