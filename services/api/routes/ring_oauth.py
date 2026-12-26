"""Authenticated Ring account-link route and registration."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from psycopg import Connection, connect
from psycopg.errors import UniqueViolation
from pydantic import ValidationError
from services.api.account_access import account_holder_member_id
from services.api.authentication import require_session_key, trusted_user_id
from services.api.login_challenges import (
    LoginRequest,
    private_digest,
    prune_rate_limits,
    reserve_rate_limit,
    source_ip,
    upsert_user_by_email,
)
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
    RingPasswordlessSessionRequest,
    link_response,
    validate_link_request,
    validate_link_timestamp,
)
from services.api.routes.ring_token_exchange import register_ring_token_exchange_route
from services.api.settings import Settings
from services.api.web_sessions import issue_session_cookie
from starlette.concurrency import run_in_threadpool

from suresight_core.billing.coverage import cache_subscription_coverage
from suresight_core.billing.subscriptions import fetch_ring_subscriptions
from suresight_core.db.refs import allocate_short_ref
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.crypto import decrypt_token, encrypt_token
from suresight_core.ring.device_discovery import (
    discover_camera_candidates,
    discover_camera_inventory,
    discover_cameras,
    validate_ring_account,
)
from suresight_core.ring.integration_completion import (
    process_ring_integration_completion,
)
from suresight_core.ring.link_claims import (
    RingLinkClaimContext,
    RingLinkClaimPersistence,
    load_ring_link_claim_context,
    mask_account_identifier,
    persist_ring_link_claim,
)
from suresight_core.ring.linking import SyncedCamera, sync_devices
from suresight_core.ring.oauth import (
    find_unclaimed_ring_token,
    is_claimed_ring_nonce_for_home,
)
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token

logger = logging.getLogger(__name__)
_RING_PASSWORDLESS_IP_LIMIT = 20
_RING_PASSWORDLESS_NONCE_LIMIT = 5
_RING_DEVICE_DISCOVERY_ATTEMPTS = 3
_RING_DEVICE_DISCOVERY_RETRY_SECONDS = 1.0


def register_ring_oauth_routes(
    app: FastAPI,
    settings: Settings,
    ring_settings: RingSettings,
) -> None:
    """Register Ring's server-to-server exchange and signed-in claim routes."""
    register_ring_token_exchange_route(app, settings, ring_settings)
    route = RingOAuthRoutes(settings, ring_settings)
    app.add_api_route("/link", route.claim_ring_link, methods=["POST"])
    app.add_api_route("/ring/passwordless-session", route.passwordless_session, methods=["POST"])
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

    async def passwordless_session(
        self,
        body: RingPasswordlessSessionRequest,
        request: Request,
        response: Response,
    ) -> dict[str, str]:
        """Sign in the Ring account bound to a fresh Appstore nonce."""
        key = (
            self.settings.web_session_signing_key.get_secret_value().encode("utf-8")
            if self.settings.web_session_signing_key is not None
            else None
        )
        key = require_session_key(key)
        now = datetime.now(UTC)
        validate_link_timestamp(body.time, now)
        ip = source_ip(request)
        with (
            connect(
                self.settings.database_url, autocommit=True, prepare_threshold=None
            ) as connection,
            connection.transaction(),
        ):
            ip_allowed = reserve_rate_limit(
                connection,
                "ring_ip",
                private_digest(key, ip),
                now,
                _RING_PASSWORDLESS_IP_LIMIT,
            )
            if ip_allowed:
                prune_rate_limits(connection, now)
            token = (
                find_unclaimed_ring_token(
                    connection,
                    body.time,
                    body.nonce,
                    self.ring_settings.appstore_hmac_key.get_secret_value(),
                    now,
                )
                if ip_allowed
                else None
            )
        if not ip_allowed:
            raise HTTPException(status_code=429, detail="Too many Ring link attempts")
        if token is None:
            raise HTTPException(status_code=400, detail="Ring link nonce is invalid")
        with (
            connect(
                self.settings.database_url, autocommit=True, prepare_threshold=None
            ) as connection,
            connection.transaction(),
        ):
            nonce_allowed = reserve_rate_limit(
                connection,
                "ring_nonce",
                private_digest(key, f"{body.time}:{body.nonce}"),
                now,
                _RING_PASSWORDLESS_NONCE_LIMIT,
            )
        if not nonce_allowed:
            raise HTTPException(status_code=429, detail="Too many Ring link attempts")
        access = decrypt_token(
            self.ring_settings.token_keyring,
            token.id,
            "access",
            token.key_version,
            token.access_token_enc,
        )
        client = ring_client_with_access_token(self.ring_settings, access, token.id)
        payload = await run_in_threadpool(client.request_json, "GET", "/v1/users/me")
        if validate_ring_account(payload) != token.ring_account_id:
            raise HTTPException(status_code=502, detail="Ring identity did not match its token")
        email = _ring_user_email(payload)
        with (
            connect(
                self.settings.database_url, autocommit=True, prepare_threshold=None
            ) as connection,
            connection.transaction(),
        ):
            user_id, _ = _find_or_create_ring_home(connection, email)
            issue_session_cookie(connection, user_id, key, now, request, response)
        return {"user_id": str(user_id)}

    async def camera_candidates(
        self, body: CameraCandidatesRequest, request: Request
    ) -> CameraCandidatesResponse:
        """Return only Ring cameras covered by an active device or location plan."""
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        validate_link_timestamp(body.time, now)
        try:
            client, expected_location, retry_empty_inventory = await run_in_threadpool(
                _resolve_candidates_client,
                self.settings,
                self.ring_settings,
                body,
                user_id,
                now,
            )
            raw_count, candidates, subscriptions = await run_in_threadpool(
                _load_camera_inventory_and_subscriptions,
                client,
                retry_empty_inventory=retry_empty_inventory,
            )
            location_candidates = (
                tuple(c for c in candidates if c.location_id == expected_location)
                if expected_location is not None
                else candidates
            )
            covered = subscriptions.covered_camera_ids(location_candidates)
            filtered = [
                CameraCandidate(
                    device_id=camera.ring_device_id,
                    name=camera.name,
                    location_id=camera.location_id,
                    subscription_covered=camera.ring_device_id in covered,
                )
                for camera in location_candidates
            ]
            logger.info(
                "ring_candidates_filtered",
                extra={
                    "raw_device_count": raw_count,
                    "camera_count": len(candidates),
                    "location_filtered_count": len(location_candidates),
                    "subscription_count": len(subscriptions.data),
                    "covered_count": len(covered),
                    "final_count": len(filtered),
                    "has_expected_location": expected_location is not None,
                },
            )
            return CameraCandidatesResponse(cameras=filtered)
        except HTTPException:
            raise
        except SureSightError as error:
            if error.code == "RING_ACCOUNT_MISMATCH":
                raise HTTPException(
                    status_code=409,
                    detail="This home is linked to a different Ring account.",
                ) from error
            if error.code == "CONFLICT":
                raise HTTPException(
                    status_code=error.http_status,
                    detail="The Ring link changed while cameras were loading. Try again.",
                ) from error
            logger.warning(
                "ring_candidates_upstream_failed",
                extra={"error_code": error.code},
            )
            raise HTTPException(
                status_code=502,
                detail="We couldn't load cameras from Ring right now. Please try again.",
            ) from error
        except ValueError as error:
            logger.warning(
                "ring_candidates_validation_failed",
                extra={
                    "error_type": type(error).__name__,
                    "validation_errors": _safe_validation_errors(error),
                },
            )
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
            activated_now = await run_in_threadpool(
                _ensure_ring_app_integration_posted,
                self.settings,
                self.ring_settings,
                context,
                discovery_client,
                body.nonce,
            )
            _, candidates, _ = await run_in_threadpool(
                _load_camera_inventory_and_subscriptions,
                discovery_client,
                retry_empty_inventory=activated_now,
            )
            available_ids = {camera.ring_device_id for camera in candidates}
            selected = tuple(camera for camera in candidates if camera.ring_device_id in camera_ids)
            selected_locations = {camera.location_id for camera in selected}
            if (
                not camera_ids.issubset(available_ids)
                or len(selected) != len(camera_ids)
                or len(selected_locations) != 1
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Select cameras from one Ring location",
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
                nonce=body.nonce,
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
        except SureSightError as error:
            if error.code == "RING_ACCOUNT_MISMATCH":
                raise HTTPException(
                    status_code=409,
                    detail="This home is linked to a different Ring account.",
                ) from error
            raise HTTPException(status_code=error.http_status, detail=error.safe_message) from error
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


def _ring_user_email(payload: object) -> str:
    """Extract and normalize the email returned by Ring's authenticated profile."""
    if not isinstance(payload, Mapping):
        raise HTTPException(status_code=502, detail="Ring user profile is invalid")
    data = cast(Mapping[str, object], payload).get("data")
    if not isinstance(data, Mapping):
        raise HTTPException(status_code=502, detail="Ring user profile is invalid")
    attributes = cast(Mapping[str, object], data).get("attributes")
    if not isinstance(attributes, Mapping):
        raise HTTPException(status_code=422, detail="Ring account does not provide an email")
    email = cast(Mapping[str, object], attributes).get("email")
    if not isinstance(email, str):
        raise HTTPException(status_code=422, detail="Ring account does not provide an email")
    try:
        normalized = LoginRequest(email=email).email
    except ValidationError as error:
        raise HTTPException(
            status_code=422, detail="Ring account does not provide a valid email"
        ) from error
    return normalized


def _find_or_create_ring_home(
    connection: Connection[tuple[object, ...]], email: str
) -> tuple[UUID, UUID]:
    """Reuse a Ring-email account or atomically create its default holder home."""
    user_id, home_id, member_id = upsert_user_by_email(connection, email), uuid4(), uuid4()
    home = connection.execute(
        """SELECT home.id FROM app.homes AS home
           JOIN app.members AS member ON member.home_id = home.id
           WHERE home.holder_user_id = %s AND member.user_id = %s
             AND member.role = 'holder' AND member.invite_status = 'accepted'
           ORDER BY home.created_at, home.id LIMIT 1""",
        (user_id, user_id),
    ).fetchone()
    if home is not None:
        if not isinstance(home[0], UUID):
            raise RuntimeError("Postgres returned an invalid Ring user's home ID")
        return user_id, home[0]
    connection.execute(
        """INSERT INTO app.homes (id, holder_user_id, name)
           VALUES (%s, %s, 'Ring Home')""",
        (home_id, user_id),
    )
    short_ref = allocate_short_ref(connection, home_id, "member")
    connection.execute(
        """INSERT INTO app.members (
               id, home_id, user_id, short_ref, display_name, role, invite_status
           ) VALUES (%s, %s, %s, %s, 'Home holder', 'holder', 'accepted')""",
        (member_id, home_id, user_id, short_ref),
    )
    return user_id, home_id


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


def _load_camera_inventory_and_subscriptions(
    client: RingClient, *, retry_empty_inventory: bool = False
):
    """Retry an empty inventory only after a fresh Appstore activation."""
    raw_count = 0
    candidates = ()
    attempts = _RING_DEVICE_DISCOVERY_ATTEMPTS if retry_empty_inventory else 1
    for attempt in range(attempts):
        raw_count, candidates = discover_camera_inventory(client)
        if raw_count > 0 or attempt + 1 == attempts:
            break
        time.sleep(_RING_DEVICE_DISCOVERY_RETRY_SECONDS)
    subscriptions = fetch_ring_subscriptions(client)
    return raw_count, candidates, subscriptions


def _ensure_ring_app_integration_posted(
    settings: Settings,
    ring_settings: RingSettings,
    context: RingLinkClaimContext,
    client: RingClient,
    nonce: str,
) -> bool:
    """Post Ring nonce verification outside the transaction under a fenced lease."""
    now = datetime.now(UTC)
    lease_id = uuid4()
    lease_seconds = (
        ring_settings.api_timeout_seconds * ring_settings.api_max_attempts
        + ring_settings.api_retry_max_seconds * (ring_settings.api_max_attempts - 1)
        + 5
    )
    with (
        connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        row = connection.execute(
            """SELECT ring_posted
               FROM app.unclaimed_ring_tokens
               WHERE id = %s AND claimed_at IS NULL AND expires_at > %s
               FOR UPDATE""",
            (context.token.id, now),
        ).fetchone()
        if row is None:
            raise SureSightError("CONFLICT", "Ring link nonce was already claimed or expired")
        if row[0] is True:
            return False
        leased = connection.execute(
            """UPDATE app.unclaimed_ring_tokens
               SET ring_post_lease_id = %s, ring_post_lease_until = %s
               WHERE id = %s AND claimed_at IS NULL AND expires_at > %s
                 AND (ring_post_lease_id IS NULL OR ring_post_lease_until <= %s)
               RETURNING id""",
            (lease_id, now + timedelta(seconds=lease_seconds), context.token.id, now, now),
        ).fetchone()
        if leased is None:
            raise SureSightError("CONFLICT", "Ring link nonce activation is already in progress")
    try:
        client.request_json(
            "POST",
            "/v1/accounts/me/app-integrations",
            payload={
                "account_identifier": mask_account_identifier(context.owner_email),
                "nonce": nonce,
            },
        )
    except Exception:
        try:
            with (
                connect(
                    settings.database_url, autocommit=True, prepare_threshold=None
                ) as connection,
                connection.transaction(),
            ):
                connection.execute(
                    """UPDATE app.unclaimed_ring_tokens
                       SET ring_post_lease_id = NULL, ring_post_lease_until = NULL
                       WHERE id = %s AND ring_post_lease_id = %s""",
                    (context.token.id, lease_id),
                )
        except Exception:
            logger.exception("ring_app_integration_lease_release_failed")
        raise
    with (
        connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        updated = connection.execute(
            """UPDATE app.unclaimed_ring_tokens
               SET ring_posted = TRUE, ring_post_lease_id = NULL, ring_post_lease_until = NULL
               WHERE id = %s AND claimed_at IS NULL AND ring_post_lease_id = %s
               RETURNING id""",
            (context.token.id, lease_id),
        ).fetchone()
        if updated is None:
            raise SureSightError("CONFLICT", "Ring link activation lease expired")
    logger.info(
        "ring_app_integration_posted",
        extra={"link_id": str(context.link_id)},
    )
    return True


def _resolve_candidates_client(
    settings: Settings,
    ring_settings: RingSettings,
    body: CameraCandidatesRequest,
    user_id: UUID,
    now: datetime,
) -> tuple[RingClient, str | None, bool]:
    """Use the matched nonce's token, or fall back to an active link for valid retries."""
    try:
        context = _load_claim_context(settings, ring_settings, body, user_id, now)
    except HTTPException as error:
        if error.status_code != 400 or not _is_claimed_nonce_for_home(
            settings, ring_settings, body, user_id
        ):
            raise
        logger.info("ring_candidates_retry_claimed_nonce")
        return _fallback_active_candidates_client(
            settings, ring_settings, body.home_id, user_id, error
        )
    except SureSightError as error:
        if error.code != "RING_LINK_ALREADY_ACTIVE":
            raise
        logger.info("ring_candidates_existing_active_link")
        return _fallback_active_candidates_client(
            settings, ring_settings, body.home_id, user_id, error
        )
    access = decrypt_token(
        ring_settings.token_keyring,
        context.token.id,
        "access",
        context.token.key_version,
        context.token.access_token_enc,
    )
    client = ring_client_with_access_token(ring_settings, access, context.link_id)
    activated_now = _ensure_ring_app_integration_posted(
        settings, ring_settings, context, client, body.nonce
    )
    logger.info(
        "ring_candidates_token_context",
        extra={
            "token_source": "matched_nonce_exchange",
            "location_scope": (
                "nonce_token_location"
                if context.token.ring_location_id is not None
                else "account_locations"
            ),
        },
    )
    return (
        client,
        context.token.ring_location_id,
        activated_now,
    )


def _is_claimed_nonce_for_home(
    settings: Settings,
    ring_settings: RingSettings,
    body: CameraCandidatesRequest,
    user_id: UUID,
) -> bool:
    """Check whether a nonce matches a claimed token belonging to this holder's active link."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        try:
            account_holder_member_id(connection, body.home_id, user_id)
        except SureSightError:
            return False
        return is_claimed_ring_nonce_for_home(
            connection,
            body.home_id,
            body.time,
            body.nonce,
            ring_settings.appstore_hmac_key.get_secret_value(),
        )


def _fallback_active_candidates_client(
    settings: Settings,
    ring_settings: RingSettings,
    home_id: UUID,
    user_id: UUID,
    original_error: HTTPException | SureSightError,
) -> tuple[RingClient, str, bool]:
    """Return the active link client or preserve the original error when no link exists."""
    try:
        client, location_id = _active_candidates_client(settings, ring_settings, home_id, user_id)
        return client, location_id, False
    except HTTPException as fallback_error:
        if fallback_error.status_code == 404:
            raise original_error from None
        raise


def _active_candidates_client(
    settings: Settings,
    ring_settings: RingSettings,
    home_id: UUID,
    user_id: UUID,
) -> tuple[RingClient, str]:
    """Load the already-active Ring link client for idempotent candidate retries."""
    link_id, location_id, client = _active_ring_client(settings, ring_settings, home_id, user_id)
    del link_id
    logger.info(
        "ring_candidates_token_context",
        extra={"token_source": "active_link_refreshed_token", "location_scope": "active_link"},
    )
    return client, location_id


def _safe_validation_errors(error: ValueError) -> list[dict[str, str]]:
    """Extract only field locations and error types without leaking untrusted values."""
    if not isinstance(error, ValidationError):
        return []
    return [
        {
            "loc": ".".join(str(part) for part in item["loc"]),
            "type": item["type"],
        }
        for item in error.errors()
    ]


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
