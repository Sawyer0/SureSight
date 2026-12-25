"""Confirmed home account deletion across app, checkpoint, and media stores."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response
from psycopg import connect
from pydantic import BaseModel, ConfigDict, Field
from services.api.account_media import S3AccountMediaPurger, S3PurgeClient
from services.api.authentication import trusted_user_id
from services.api.login_challenges import AccountDeletionEmailSender
from services.api.metrics import ApiMetrics
from services.api.settings import Settings
from services.api.web_sessions import SESSION_COOKIE_NAME, revoke_cookie

from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.client import RingAuthorizationError, RingClient
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token

logger = logging.getLogger(__name__)
_APPSTORE_INSTRUCTIONS = (
    "Your SureSight data was deleted. If Ring could not unlink the integration, "
    "open the Ring Appstore and remove SureSight from linked apps."
)


class AccountDeletionRequest(BaseModel):
    """Explicit single-holder deletion request; identity comes from the session."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    home_id: UUID
    confirmation_phrase: str = Field(pattern=r"^DELETE MY DATA$")


def register_account_routes(
    app: FastAPI,
    settings: Settings,
    ring_settings: RingSettings | None = None,
    s3_client: S3PurgeClient | None = None,
    email_sender: AccountDeletionEmailSender | None = None,
) -> None:
    """Register an account purge endpoint with explicit storage configuration."""
    app.add_api_route(
        "/account",
        _delete_account_endpoint(settings, ring_settings, s3_client, email_sender, app),
        methods=["DELETE"],
        status_code=200,
    )


def _delete_account_endpoint(
    settings: Settings,
    ring_settings: RingSettings | None,
    s3_client: S3PurgeClient | None,
    email_sender: AccountDeletionEmailSender | None,
    app: FastAPI,
):
    def delete_account(
        body: AccountDeletionRequest, request: Request, response: Response
    ) -> dict[str, object]:
        user_id = trusted_user_id(request)
        _require_purge_configuration(settings, email_sender)
        thread_ids, ring_link_id, owner_email = _account_holder_context(
            settings, body.home_id, user_id
        )
        if ring_link_id is not None and ring_settings is None:
            raise HTTPException(status_code=503, detail="Ring unlink is not configured")
        request_id = new_ulid()
        logger.info(
            "account_purge_requested",
            extra={"home_id": str(body.home_id), "request_id": request_id},
        )
        appstore_unlink_required = False
        if ring_link_id is not None and ring_settings is not None:
            metrics = getattr(app.state, "api_metrics", None)
            if not isinstance(metrics, ApiMetrics):
                raise RuntimeError("API metrics are unavailable for Ring token refresh")
            observer: Callable[[], None] = metrics.observe_ring_token_refresh_failure
            appstore_unlink_required = _unlink_ring(
                settings,
                ring_settings,
                ring_link_id,
                request_id,
                observer,
            )
        try:
            media_count = S3AccountMediaPurger(
                settings.media_s3_bucket or "",
                settings.aws_region or "",
                s3_client,
            ).purge_home(body.home_id)
            _delete_checkpoints(settings, thread_ids)
            _purge_app_home(settings, body.home_id, user_id)
        except Exception as error:
            logger.exception(
                "account_purge_failed",
                extra={"home_id": str(body.home_id), "request_id": request_id},
            )
            raise HTTPException(
                status_code=503,
                detail="SureSight could not confirm that all account data was deleted",
            ) from error
        email_sent = False
        if email_sender is not None:
            with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
                receipt = email_sender.send_account_deletion_confirmation(owner_email, conn)
            email_sent = receipt.state == "sent"
            if not email_sent:
                logger.error(
                    "account_purge_confirmation_email_failed",
                    extra={
                        "home_id": str(body.home_id),
                        "request_id": request_id,
                        "error_code": receipt.error_code,
                    },
                )
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            conn.execute(
                """UPDATE app.web_sessions SET revoked_at = %s
                   WHERE user_id = %s AND revoked_at IS NULL""",
                (datetime.now(UTC), user_id),
            )
        token = request.cookies.get(SESSION_COOKIE_NAME)
        if token:
            with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
                revoke_cookie(conn, token, datetime.now(UTC))
        response.delete_cookie(
            SESSION_COOKIE_NAME, path="/", httponly=True, secure=True, samesite="lax"
        )
        logger.info(
            "account_purge_completed",
            extra={
                "home_id": str(body.home_id),
                "request_id": request_id,
                "media_objects_deleted": media_count,
            },
        )
        return {
            "status": "deleted",
            "deleted_media_objects": media_count,
            "ring_appstore_unlink_required": appstore_unlink_required,
            "confirmation_email_sent": email_sent,
            "message": _APPSTORE_INSTRUCTIONS,
        }

    return delete_account


def _require_purge_configuration(
    settings: Settings, email_sender: AccountDeletionEmailSender | None
) -> None:
    required = (
        settings.account_purge_database_url,
        settings.langgraph_database_url,
        settings.media_s3_bucket,
        settings.aws_region,
    )
    if any(value is None or not value for value in required):
        raise HTTPException(status_code=503, detail="Account deletion is not configured")
    if email_sender is None:
        raise HTTPException(status_code=503, detail="Account deletion email is not configured")


def _account_holder_context(
    settings: Settings, home_id: UUID, user_id: UUID
) -> tuple[tuple[str, ...], UUID | None, str]:
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
        row = conn.execute(
            """SELECT member.id, link.id, lower(user_row.email)
               FROM app.homes home
               JOIN app.members member ON member.home_id = home.id
               JOIN app.users user_row ON user_row.id = member.user_id
               LEFT JOIN app.ring_links link ON link.home_id = home.id
               WHERE home.id = %s AND home.holder_user_id = %s
                 AND member.user_id = %s AND member.role = 'holder'
                 AND member.invite_status = 'accepted'
               """,
            (home_id, user_id, user_id),
        ).fetchone()
        if (
            row is None
            or not isinstance(row[0], UUID)
            or not isinstance(row[2], str)
            or "@" not in row[2]
        ):
            raise HTTPException(
                status_code=403,
                detail="The signed-in account holder is required to delete this home",
            )
        if row[1] is not None and not isinstance(row[1], UUID):
            raise RuntimeError("Postgres returned an invalid Ring link identifier")
        thread_rows = conn.execute(
            "SELECT thread_id FROM app.agent_threads WHERE home_id = %s ORDER BY thread_id",
            (home_id,),
        ).fetchall()
    thread_ids = tuple(value[0] for value in thread_rows if isinstance(value[0], str))
    return thread_ids, row[1], row[2]


def _delete_checkpoints(settings: Settings, thread_ids: tuple[str, ...]) -> None:
    if settings.langgraph_database_url is None:
        raise RuntimeError("LangGraph deletion connection is not configured")
    if not thread_ids:
        return
    with (
        connect(settings.langgraph_database_url, autocommit=True, prepare_threshold=None) as conn,
        conn.transaction(),
    ):
        for table in ("checkpoint_writes", "checkpoints", "checkpoint_blobs"):
            conn.execute(
                f"DELETE FROM langgraph.{table} WHERE thread_id = ANY(%s)",
                (list(thread_ids),),
            )


def _purge_app_home(settings: Settings, home_id: UUID, user_id: UUID) -> None:
    if settings.account_purge_database_url is None:
        raise RuntimeError("Account purge connection is not configured")
    with (
        connect(
            settings.account_purge_database_url, autocommit=True, prepare_threshold=None
        ) as conn,
        conn.transaction(),
    ):
        conn.execute("SELECT app.purge_home_account(%s, %s)", (home_id, user_id))


def _unlink_ring(
    settings: Settings,
    ring_settings: RingSettings,
    link_id: UUID,
    request_id: str,
    observe_refresh_failure: Callable[[], None] | None,
) -> bool:
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
        token = get_ring_token(
            conn,
            link_id,
            ring_settings,
            request_id,
            observe_refresh_failure=observe_refresh_failure,
        )
        client = RingClient(ring_settings, link_id, lambda _: token)
        try:
            client.request_json("DELETE", "/v1/accounts/me/app-integrations")
        except RingAuthorizationError as error:
            if error.status_code == 403:
                logger.info(
                    "ring_appstore_unlink_required",
                    extra={"ring_link_id": str(link_id), "request_id": request_id},
                )
                return True
            raise
    return False
