"""Read-only confirmation details for the companion web approval view."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from services.api.authentication import trusted_user_id
from services.api.settings import Settings


def register_confirmation_detail_route(app: FastAPI, settings: Settings) -> None:
    """Register the authenticated read-only confirmation summary endpoint."""
    app.add_api_route(
        "/confirm/{confirmation_id}",
        _confirmation_detail_endpoint(settings),
        methods=["GET"],
    )


def _confirmation_detail_endpoint(
    settings: Settings,
) -> Callable[[UUID, Request], dict[str, str]]:
    def get_confirmation(confirmation_id: UUID, request: Request) -> dict[str, str]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            row = connection.execute(
                """
                SELECT confirmation.status, confirmation.changes, confirmation.expires_at,
                       home.timezone, actor.display_name
                FROM app.pending_confirmations AS confirmation
                JOIN app.homes AS home ON home.id = confirmation.home_id
                JOIN app.members AS actor ON actor.id = confirmation.actor_member_id
                WHERE confirmation.id = %s
                  AND EXISTS (
                      SELECT 1 FROM app.members AS approver
                      WHERE approver.home_id = confirmation.home_id
                        AND approver.user_id = %s AND approver.invite_status = 'accepted'
                        AND approver.id = ANY(confirmation.required_approver_ids)
                  )
                """,
                (confirmation_id, user_id),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Confirmation was not found")
        status, changes, expires_at, timezone, requested_by = row
        if not isinstance(status, str) or not isinstance(changes, list):
            raise RuntimeError("Postgres returned invalid confirmation details")
        if not isinstance(timezone, str) or not isinstance(requested_by, str):
            raise RuntimeError("Postgres returned invalid confirmation context")
        if not isinstance(expires_at, datetime):
            raise RuntimeError("Postgres returned an invalid confirmation expiry")
        if status == "pending" and expires_at <= datetime.now(UTC):
            status = "expired"
        if status == "superseded":
            status = "expired"
        return {
            "id": str(confirmation_id),
            "status": status,
            "summary": _confirmation_summary(cast(list[object], changes)),
            "requestedBy": requested_by,
            "expiresAt": expires_at.isoformat(),
            "timezone": timezone,
        }

    return get_confirmation


def _confirmation_summary(changes: list[object]) -> str:
    descriptions: list[str] = []
    for change in changes:
        if not isinstance(change, Mapping):
            raise RuntimeError("Postgres returned malformed confirmation changes")
        change_fields = cast(Mapping[str, object], change)
        raw_type = change_fields.get("type")
        if not isinstance(raw_type, str):
            raise RuntimeError("Postgres returned malformed confirmation changes")
        change_type = raw_type.replace("_", " ")
        parameters = change_fields.get("params")
        detail = json.dumps(parameters, ensure_ascii=False, sort_keys=True) if parameters else ""
        label = change_type[0].upper() + change_type[1:]
        descriptions.append(f"{label}: {detail}" if detail else label)
    if not descriptions:
        raise RuntimeError("Postgres returned an empty confirmation change batch")
    return "; ".join(descriptions)
