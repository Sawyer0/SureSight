"""Local-only API process for real browser-to-FastAPI integration tests."""

from __future__ import annotations

import secrets
import threading
from uuid import UUID, uuid4

import uvicorn
from fastapi import FastAPI, HTTPException
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from services.api.main import create_app
from services.api.settings import Settings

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

    def seed(self, email: str) -> UUID:
        with self._lock:
            if self._ids is not None:
                raise HTTPException(status_code=409, detail="An E2E scenario already exists")
            user_id, home_id, member_id = (uuid4() for _ in range(3))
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
            self._ids = (user_id, home_id)
            return home_id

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
        home_id = scenario.seed(body.email)
        return {
            "email": body.email,
            "home_id": str(home_id),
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
