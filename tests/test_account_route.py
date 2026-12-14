"""Account deletion response and request-audit behavior with S3 Stubber."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from pydantic import SecretStr
from services.api.routes import account
from services.api.routes.account import AccountDeletionRequest, register_account_routes
from services.api.settings import Settings
from starlette.requests import Request
from starlette.responses import Response

from support_keys import SureSightTestKeys
from suresight_core.channels.delivery_types import ProviderReceipt
from test_account_media import stubbed_s3_client


class NoopConnection:
    """Minimal fake for the post-purge session-revocation statement."""

    def __enter__(self) -> NoopConnection:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, query: str, params: tuple[object, ...]) -> None:
        assert "web_sessions" in query
        assert params


class FakeAccountDeletionEmailSender:
    def __init__(self) -> None:
        self.recipients: list[str] = []

    def send_account_deletion_confirmation(self, email: str, connection: object) -> ProviderReceipt:
        self.recipients.append(email)
        return ProviderReceipt("sent", "provider-message")

    def execute(self, query: str, params: tuple[object, ...]) -> None:
        assert "web_sessions" in query
        assert params


def test_account_purge_logs_request_and_returns_success_only_after_s3(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    user_id = UUID("00000000-0000-4000-8000-000000000004")
    home_id = UUID("00000000-0000-4000-8000-000000000005")
    email = "holder@example.test"
    email_sender = FakeAccountDeletionEmailSender()
    media_client, stubber = stubbed_s3_client()
    bucket = "suresight-test-media"
    events: list[str] = []

    def capture_info(event: str, **fields: object) -> None:
        events.append(event)

    with stubber:
        stubber.add_response("get_bucket_versioning", {}, {"Bucket": bucket})
        stubber.add_response(
            "list_objects_v2",
            {"Contents": []},
            {"Bucket": bucket, "Prefix": f"homes/{home_id}/"},
        )

        def account_holder_context(
            settings: Settings,
            selected_home_id: UUID,
            selected_user_id: UUID,
        ) -> tuple[tuple[str, ...], UUID | None, str]:
            assert (selected_home_id, selected_user_id) == (
                home_id,
                user_id,
            )
            return (), None, email

        def delete_checkpoints(settings: Settings, thread_ids: tuple[str, ...]) -> None:
            assert not thread_ids

        def purge_app_home(
            settings: Settings, selected_home_id: UUID, selected_user_id: UUID
        ) -> None:
            assert (selected_home_id, selected_user_id) == (home_id, user_id)

        monkeypatch.setattr(account, "_account_holder_context", account_holder_context)
        monkeypatch.setattr(account, "_delete_checkpoints", delete_checkpoints)
        monkeypatch.setattr(account, "_purge_app_home", purge_app_home)

        def fake_connect(*args: object, **kwargs: object) -> NoopConnection:
            return NoopConnection()

        monkeypatch.setattr(account, "connect", fake_connect)
        monkeypatch.setattr(account.logger, "info", capture_info)
        settings = Settings(
            database_url="postgresql://suresight_rw@localhost/suresight",
            app_alembic_head="test-head",
            web_session_signing_key=SecretStr(suresight_test_keys.text("web-session-signing")),
            account_purge_database_url="postgresql://suresight_account_purge@localhost/suresight",
            langgraph_database_url="postgresql://langgraph_rw@localhost/suresight",
            media_s3_bucket=bucket,
            aws_region="us-east-1",
        )
        app = FastAPI()
        register_account_routes(app, settings, s3_client=media_client, email_sender=email_sender)

        request = Request(
            {
                "type": "http",
                "method": "DELETE",
                "path": "/account",
                "headers": [],
                "query_string": b"",
                "server": ("test", 80),
                "client": ("127.0.0.1", 123),
            }
        )
        request.state.user_id = user_id
        endpoint = cast(
            Callable[[AccountDeletionRequest, Request, Response], dict[str, object]],
            cast(APIRoute, app.routes[-1]).endpoint,
        )
        response = Response()
        result = endpoint(
            AccountDeletionRequest(home_id=home_id, confirmation_phrase="DELETE MY DATA"),
            request,
            response,
        )
    assert result["status"] == "deleted"
    assert result["deleted_media_objects"] == 0
    assert result["confirmation_email_sent"] is True
    assert email_sender.recipients == [email]
    assert "Ring Appstore" in str(result["message"])
    assert "suresight_session" in response.headers["set-cookie"]
    assert events == ["account_purge_requested", "account_purge_completed"]
    stubber.assert_no_pending_responses()
