"""Verified-user Change Assistant review preference."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, StrictBool
from services.api.authentication import trusted_user_id
from services.api.settings import Settings


class ChangeReviewPreference(BaseModel):
    """Whether eligible Change Assistant changes require a proposal and approval."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    require_change_review: StrictBool


def register_change_review_settings_routes(app: FastAPI, settings: Settings) -> None:
    """Register account-scoped review preference read and update endpoints."""
    app.add_api_route(
        "/account/change-review-preference",
        read_change_review_preference(settings),
        methods=["GET"],
    )
    app.add_api_route(
        "/account/change-review-preference",
        update_change_review_preference(settings),
        methods=["PUT"],
    )


def read_change_review_preference(
    settings: Settings,
) -> Callable[[Request], ChangeReviewPreference]:
    """Read the verified user's preference, defaulting only through schema state."""

    def read(request: Request) -> ChangeReviewPreference:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            row = _load_preference(connection, user_id)
        return ChangeReviewPreference(require_change_review=row)

    return read


def update_change_review_preference(
    settings: Settings,
) -> Callable[[ChangeReviewPreference, Request], ChangeReviewPreference]:
    """Update only the verified user's review preference."""

    def update(body: ChangeReviewPreference, request: Request) -> ChangeReviewPreference:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            row = connection.execute(
                """UPDATE app.users SET require_change_review = %s, updated_at = %s
                   WHERE id = %s RETURNING require_change_review""",
                (body.require_change_review, _now_utc(), user_id),
            ).fetchone()
        if row is None:
            raise RuntimeError("The verified user preference row was not found")
        if type(row[0]) is not bool:
            raise RuntimeError("Postgres returned an invalid change review preference")
        return ChangeReviewPreference(require_change_review=row[0])

    return update


def _load_preference(connection: Connection[tuple[object, ...]], user_id: UUID) -> bool:
    row = connection.execute(
        "SELECT require_change_review FROM app.users WHERE id = %s", (user_id,)
    ).fetchone()
    if row is None:
        raise RuntimeError("The verified user preference row was not found")
    if type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid change review preference")
    return row[0]


def _now_utc() -> datetime:
    return datetime.now(UTC)
