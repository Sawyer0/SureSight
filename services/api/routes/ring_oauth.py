"""Authenticated Ring account-link route and registration."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from psycopg.errors import UniqueViolation
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.routes.ring_clients import (
    ring_client_with_access_token,
)
from services.api.routes.ring_oauth_contract import (
    AddCameraRequest,
    CameraCandidate,
    CameraCandidatesRequest,
    CameraCandidatesResponse,
    LinkRequest,
    ManagedCameraCandidate,
    ManagedCameraCandidatesResponse,
    link_response,
    validate_link_request,
)
from services.api.routes.ring_token_exchange import register_ring_token_exchange_route
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.billing.coverage import cache_subscription_coverage
from suresight_core.billing.subscriptions import fetch_ring_subscriptions
from suresight_core.ring.client import RingClient
from suresight_core.ring.crypto import decrypt_token, encrypt_token
from suresight_core.ring.device_discovery import discover_camera_candidates, discover_cameras
from suresight_core.ring.integration_completion import (
    process_ring_integration_completion,
)
from suresight_core.ring.link_claims import (
    RingLinkClaimContext,
    RingLinkClaimPersistence,
    load_ring_link_claim_context,
    persist_ring_link_claim,
)
from suresight_core.ring.linking import SyncedCamera, sync_devices
from suresight_core.ring.oauth import find_unclaimed_ring_token
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token


def register_ring_oauth_routes(
    app: FastAPI,
    settings: Settings,
    ring_settings: RingSettings,
) -> None:
    """Register Ring's server-to-server exchange and signed-in claim routes."""
    register_ring_token_exchange_route(app, settings, ring_settings)
    route = RingOAuthRoutes(settings, ring_settings)
    app.add_api_route("/link", route.claim_ring_link, methods=["POST"])
    app.add_api_route("/ring/candidates", route.camera_candidates, methods=["POST"])
    app.add_api_route(
        "/homes/{home_id}/ring/cameras", route.managed_camera_candidates, methods=["GET"]
    )
    app.add_api_route("/homes/{home_id}/ring/cameras", route.add_managed_camera, methods=["POST"])


class RingOAuthRoutes:
    """Hold validated settings for the authenticated Ring link route."""

    def __init__(self, settings: Settings, ring_settings: RingSettings) -> None:
        self.settings = settings
        self.ring_settings = ring_settings

    async def camera_candidates(
        self, body: CameraCandidatesRequest, request: Request
    ) -> CameraCandidatesResponse:
        """Return only Ring cameras covered by an active device or location plan."""
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        if abs(int(now.timestamp() * 1000) - body.time) > 600_000:
            raise HTTPException(status_code=400, detail="Ring link nonce has expired")
        try:
            context = _load_claim_context(self.settings, self.ring_settings, body, user_id, now)
            access = decrypt_token(
                self.ring_settings.token_keyring,
                context.token.id,
                "access",
                context.token.key_version,
                context.token.access_token_enc,
            )
            client = ring_client_with_access_token(self.ring_settings, access, context.link_id)
            candidates, subscriptions = await run_in_threadpool(_load_camera_candidates, client)
            covered = subscriptions.covered_camera_ids(candidates)
            return CameraCandidatesResponse(
                cameras=[
                    CameraCandidate(
                        device_id=camera.ring_device_id,
                        name=camera.name,
                        location_id=camera.location_id,
                    )
                    for camera in candidates
                    if camera.ring_device_id in covered
                ]
            )
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(
                status_code=422, detail="Ring camera candidates are invalid"
            ) from error

    async def managed_camera_candidates(
        self, home_id: UUID, request: Request
    ) -> ManagedCameraCandidatesResponse:
        """List discovered cameras with Ring coverage and SureSight mapping state."""
        user_id = trusted_user_id(request)
        link_id, location_id, client = _active_ring_client(
            self.settings, self.ring_settings, home_id, user_id
        )
        del link_id
        candidates, subscriptions = await run_in_threadpool(_load_camera_candidates, client)
        covered = subscriptions.covered_camera_ids(candidates)
        with connect(
            self.settings.database_url, autocommit=True, prepare_threshold=None
        ) as connection:
            rows = connection.execute(
                "SELECT ring_device_id FROM app.devices WHERE home_id = %s",
                (home_id,),
            ).fetchall()
        added_ids = {row[0] for row in rows if isinstance(row[0], str)}
        return ManagedCameraCandidatesResponse(
            cameras=[
                ManagedCameraCandidate(
                    device_id=camera.ring_device_id,
                    name=camera.name,
                    location_id=camera.location_id,
                    added_to_suresight=(
                        camera.ring_device_id in added_ids and camera.ring_device_id in covered
                    ),
                    subscription_covered=camera.ring_device_id in covered,
                )
                for camera in candidates
                if camera.location_id == location_id
            ]
        )

    async def add_managed_camera(
        self, home_id: UUID, body: AddCameraRequest, request: Request
    ) -> dict[str, str]:
        """Add one explicitly holder-selected, currently covered Ring camera."""
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        link_id, location_id, client = _active_ring_client(
            self.settings, self.ring_settings, home_id, user_id
        )
        candidates, subscriptions = await run_in_threadpool(_load_camera_candidates, client)
        covered = subscriptions.covered_camera_ids(candidates)
        selected = next(
            (
                camera
                for camera in candidates
                if camera.ring_device_id == body.device_id
                and camera.location_id == location_id
                and camera.ring_device_id in covered
            ),
            None,
        )
        if selected is None:
            raise HTTPException(
                status_code=422,
                detail="Select a camera covered by an active Ring subscription",
            )
        discovered = await run_in_threadpool(
            discover_cameras,
            client,
            frozenset({body.device_id}),
            candidates=(selected,),
        )
        with connect(
            self.settings.database_url, autocommit=True, prepare_threshold=None
        ) as connection:
            synced = sync_devices(
                connection,
                link_id,
                None,
                frozenset({body.device_id}),
                now,
                discovered_cameras=discovered,
            )
            camera_row = connection.execute(
                "SELECT id FROM app.devices WHERE home_id = %s AND ring_device_id = %s",
                (home_id, body.device_id),
            ).fetchone()
            if camera_row is None or not isinstance(camera_row[0], UUID):
                raise RuntimeError("Postgres returned an invalid added camera ID")
            cache_subscription_coverage(
                connection,
                home_id,
                location_id,
                ((camera_row[0], body.device_id),),
                subscriptions,
                now,
                now,
            )
        if len(synced) != 1:
            raise RuntimeError("Ring camera selection did not persist one camera")
        return {"status": "added"}

    async def claim_ring_link(self, body: LinkRequest, request: Request) -> dict[str, object]:
        """Validate the caller, discover cameras, atomically persist, then complete Ring."""
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        validate_link_request(body, now)
        try:
            context = _load_claim_context(self.settings, self.ring_settings, body, user_id, now)
            camera_ids = frozenset(body.camera_device_ids)
            staged_access = decrypt_token(
                self.ring_settings.token_keyring,
                context.token.id,
                "access",
                context.token.key_version,
                context.token.access_token_enc,
            )
            staged_refresh = decrypt_token(
                self.ring_settings.token_keyring,
                context.token.id,
                "refresh",
                context.token.key_version,
                context.token.refresh_token_enc,
            )
            discovery_client = ring_client_with_access_token(
                self.ring_settings, staged_access, context.link_id
            )
            candidates, subscriptions = await run_in_threadpool(
                _load_camera_candidates, discovery_client
            )
            covered = subscriptions.covered_camera_ids(candidates)
            available_ids = {camera.ring_device_id for camera in candidates}
            if not camera_ids.issubset(covered) or not camera_ids.issubset(available_ids):
                raise HTTPException(
                    status_code=422,
                    detail="Select cameras covered by an active Ring subscription",
                )
            cameras = await run_in_threadpool(
                discover_cameras,
                discovery_client,
                camera_ids,
                candidates=candidates,
            )
            key_version, access_envelope, refresh_envelope = _encrypted_link_values(
                self.ring_settings, context.link_id, staged_access, staged_refresh
            )
            claim = RingLinkClaimPersistence(
                home_id=body.home_id,
                user_id=user_id,
                context=context,
                location_id=cameras[0].location_id,
                access_envelope=access_envelope,
                refresh_envelope=refresh_envelope,
                key_version=key_version,
                access_expires_at=context.token.access_expires_at,
                camera_ids=camera_ids,
                cameras=cameras,
                client=None,
                now=now,
            )
            await run_in_threadpool(
                _verify_ring_integration,
                discovery_client,
                context.owner_email,
                body.nonce,
            )
            synced, completion_job_id = _persist_claim(self.settings, claim)
            integration_status = await run_in_threadpool(
                process_ring_integration_completion,
                self.settings.database_url,
                self.ring_settings,
                str(uuid4()),
                now,
                job_id=completion_job_id,
            )
            if integration_status is None:
                raise RuntimeError("Ring integration completion job was not claimable")
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(status_code=422, detail="Ring link selection is invalid") from error
        except UniqueViolation as error:
            raise HTTPException(
                status_code=409,
                detail="This Ring location is already linked to another home",
            ) from error
        return link_response(context.link_id, synced, integration_status)


def _load_claim_context(
    settings: Settings,
    ring_settings: RingSettings,
    body: LinkRequest | CameraCandidatesRequest,
    user_id: UUID,
    now: datetime,
) -> RingLinkClaimContext:
    """Read the staged token and home metadata, then close the DB connection."""
    with connect(
        settings.database_url,
        autocommit=True,
        prepare_threshold=None,
    ) as connection:
        token = find_unclaimed_ring_token(
            connection,
            body.time,
            body.nonce,
            ring_settings.appstore_hmac_key.get_secret_value(),
            now,
        )
        if token is None:
            raise HTTPException(status_code=400, detail="Ring link nonce is invalid")
        return load_ring_link_claim_context(connection, body.home_id, user_id, token)


def _active_ring_client(
    settings: Settings,
    ring_settings: RingSettings,
    home_id: UUID,
    user_id: UUID,
) -> tuple[UUID, str, RingClient]:
    """Authorize the home holder and load the active link's refreshed token."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        account_holder_member_id(connection, home_id, user_id)
        link = connection.execute(
            """SELECT id, ring_location_id FROM app.ring_links
               WHERE home_id = %s AND status = 'active'""",
            (home_id,),
        ).fetchone()
        if link is None:
            raise HTTPException(status_code=404, detail="An active Ring link was not found")
        link_id, location_id = link
        if not isinstance(link_id, UUID) or not isinstance(location_id, str):
            raise RuntimeError("Postgres returned invalid active Ring link metadata")
        access_token = get_ring_token(
            connection,
            link_id,
            ring_settings,
            request_id=str(uuid4()),
        )
    return link_id, location_id, ring_client_with_access_token(ring_settings, access_token, link_id)


def _load_camera_candidates(client: RingClient):
    """Fetch camera inventory and Ring's current subscription snapshot."""
    return discover_camera_candidates(client), fetch_ring_subscriptions(client)


def _encrypted_link_values(
    ring_settings: RingSettings,
    link_id: UUID,
    access_value: str,
    refresh_value: str,
) -> tuple[int, bytes, bytes]:
    """Encrypt staged tokens with the stable link ID as authenticated context."""
    key_version, access_envelope = encrypt_token(
        ring_settings.token_keyring, link_id, "access", access_value
    )
    _, refresh_envelope = encrypt_token(
        ring_settings.token_keyring, link_id, "refresh", refresh_value
    )
    return key_version, access_envelope, refresh_envelope


def _persist_claim(
    settings: Settings,
    claim: RingLinkClaimPersistence,
) -> tuple[tuple[SyncedCamera, ...], int]:
    """Persist the token claim, devices, and durable Ring completion job."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return persist_ring_link_claim(connection, claim)


def _verify_ring_integration(client: RingClient, account_identifier: str, nonce: str) -> None:
    """Validate Ring's time-limited nonce before committing the local link."""
    client.request_json(
        "POST",
        "/v1/accounts/me/app-integrations",
        payload={"account_identifier": account_identifier, "nonce": nonce},
    )
