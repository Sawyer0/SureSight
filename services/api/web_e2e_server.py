"""Local-only API process for real browser-to-FastAPI integration tests."""

from __future__ import annotations

import secrets
import threading
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import uvicorn
from fastapi import FastAPI, HTTPException
from psycopg import Connection, connect
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from services.api.main import create_app
from services.api.settings import Settings

from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.channels.delivery_types import ProviderReceipt
from suresight_core.channels.provider_settings import DeliveryProviderSettings


class ScenarioRequest(BaseModel):
    """Synthetic identity requested by the local Playwright suite."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    email: str = Field(pattern=r"^web-e2e-[a-f0-9-]+@example\.test$")


class EmailCodeCapture:
    """Capture OTPs in process without making a provider request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._code: str | None = None

    def send_code(
        self, email: str, code: str, connection: Connection[tuple[object, ...]]
    ) -> ProviderReceipt:
        del email, connection
        with self._lock:
            self._code = code
        return ProviderReceipt("sent", provider_message_id="web-e2e-mailbox")

    def take_code(self) -> str | None:
        with self._lock:
            code, self._code = self._code, None
        return code


class ScenarioRecords:
    """Own and remove the synthetic user and home used by this API process."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._ids: tuple[UUID, UUID] | None = None

    def seed(self, email: str) -> tuple[UUID, UUID]:
        with self._lock:
            if self._ids is not None:
                raise HTTPException(status_code=409, detail="An E2E scenario already exists")
            user_id, home_id, member_id, confirmation_id = (uuid4() for _ in range(4))
            now = datetime.now(UTC)
            change = ValidatedChange(
                "set_away",
                {"until": (now + timedelta(hours=1)).isoformat(), "note": "Browser integration"},
            )
            with (
                connect(
                    self._settings.database_url,
                    autocommit=True,
                    prepare_threshold=None,
                ) as connection,
                connection.transaction(),
            ):
                connection.execute(
                    "INSERT INTO app.users (id, email, display_name) VALUES (%s, %s, %s)",
                    (user_id, email, "Browser E2E Holder"),
                )
                connection.execute(
                    """INSERT INTO app.homes (id, holder_user_id, name, timezone)
                       VALUES (%s, %s, 'Browser E2E Home', 'America/New_York')""",
                    (home_id, user_id),
                )
                connection.execute(
                    """INSERT INTO app.members (
                           id, home_id, user_id, short_ref, display_name, role, invite_status
                       ) VALUES (%s, %s, %s, %s, 'Browser E2E Holder', 'holder', 'accepted')""",
                    (member_id, home_id, user_id, f"m-{member_id}"),
                )
                connection.execute(
                    """INSERT INTO app.pending_confirmations (
                           id, home_id, actor_member_id, actor_user_id, actor_role,
                           actor_can_look_in, actor_is_person_at_home, elicitation_id,
                           approval_mode, channel, required_approver_ids, approved_by_ids,
                           changes, batch_hash,
                           status, expires_at
                       ) VALUES (
                           %s, %s, %s, %s, 'holder', FALSE, FALSE, %s, 'multi_party', 'app',
                           %s, ARRAY[]::uuid[], %s, %s, 'pending', %s
                       )""",
                    (
                        confirmation_id,
                        home_id,
                        member_id,
                        user_id,
                        f"web-e2e-confirm-{confirmation_id}",
                        [member_id],
                        Jsonb([change.as_json()]),
                        canonical_batch_hash((change,)),
                        now + timedelta(minutes=20),
                    ),
                )
            self._ids = (user_id, home_id)
            return home_id, confirmation_id

    def remove(self) -> None:
        with self._lock:
            ids, self._ids = self._ids, None
        if ids is None:
            return
        user_id, home_id = ids
        with connect(
            self._settings.database_url,
            autocommit=True,
            prepare_threshold=None,
        ) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def build_app() -> FastAPI:
    """Create the normal API with local OTP capture and isolated seed routes."""
    configured = Settings.load().model_copy(
        update={"web_session_signing_key": SecretStr(secrets.token_urlsafe(48))}
    )
    mail = EmailCodeCapture()
    scenario = ScenarioRecords(configured)
    app = create_app(
        configured,
        provider_settings=DeliveryProviderSettings(environment="local"),
        email_sender=mail,
    )

    @app.post("/__e2e/scenario")
    def seed_scenario(body: ScenarioRequest) -> dict[str, str]:
        home_id, confirmation_id = scenario.seed(body.email)
        return {
            "email": body.email,
            "home_id": str(home_id),
            "confirmation_id": str(confirmation_id),
        }

    @app.get("/__e2e/mailbox")
    def read_mailbox() -> dict[str, str]:
        code = mail.take_code()
        if code is None:
            raise HTTPException(status_code=404, detail="No sign-in code is waiting")
        return {"code": code}

    @app.post("/__e2e/cleanup", status_code=204)
    def clean_scenario() -> None:
        scenario.remove()

    return app


app = build_app()


def main() -> None:
    """Serve the local integration API on the configured health listener."""
    settings = Settings.load()
    uvicorn.run(app, host=settings.health_host, port=settings.health_port)


if __name__ == "__main__":
    main()
