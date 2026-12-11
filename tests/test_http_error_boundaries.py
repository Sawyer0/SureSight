"""FastAPI error-boundary tests for the error-boundaries OpenSpec requirement."""

from typing import cast

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from services.api.routes.ring_oauth import RingOAuthRoutes
from services.api.settings import Settings

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.domain.errors import SureSightError
from suresight_core.http.error_boundaries import register_fastapi_error_boundaries
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.settings import RingSettings


def _test_app() -> FastAPI:
    app = FastAPI()
    register_fastapi_error_boundaries(app)

    @app.get("/coded")
    async def coded_error() -> None:
        raise SureSightError("RING_UNAVAILABLE", "Ring is temporarily unavailable")

    @app.get("/subscription-inactive")
    async def subscription_inactive() -> None:
        raise ChangeApplicationError(
            "SUBSCRIPTION_INACTIVE", "Paid camera features require an active subscription"
        )

    @app.get("/unmapped")
    async def unmapped_error() -> None:
        raise SureSightError("UNREGISTERED_TEST_CODE", "private backend diagnostic")

    @app.get("/runtime")
    async def runtime_error() -> None:
        raise RuntimeError("private SQL detail: select secret_value")

    @app.get("/unauthorized")
    async def unauthorized() -> None:
        raise HTTPException(status_code=401, detail="Sign in is required")

    @app.get("/validated")
    async def validated(count: int) -> dict[str, int]:
        return {"count": count}

    return app


def _unauthenticated_link_app() -> FastAPI:
    app = FastAPI()
    register_fastapi_error_boundaries(app)
    route = RingOAuthRoutes(cast(Settings, object()), cast(RingSettings, object()))
    app.add_api_route("/link", route.claim_ring_link, methods=["POST"])
    return app


async def test_coded_error_uses_canonical_disposition_and_request_id() -> None:
    """Error boundary requirement: coded errors return their canonical status and code."""
    request_id = new_ulid()
    client = AsyncClient(
        transport=ASGITransport(app=_test_app(), raise_app_exceptions=False),
        base_url="http://test",
    )

    async with client:
        response = await client.get("/coded", headers={"X-Request-ID": request_id})

    assert response.status_code == 503
    assert response.json() == {
        "code": "RING_UNAVAILABLE",
        "detail": "Ring is temporarily unavailable",
        "request_id": request_id,
    }


async def test_subscription_inactive_application_error_is_a_client_error() -> None:
    """Stage 4 entitlement exceptions stay 4xx through FastAPI's boundary."""
    request_id = new_ulid()
    client = AsyncClient(
        transport=ASGITransport(app=_test_app(), raise_app_exceptions=False),
        base_url="http://test",
    )

    async with client:
        response = await client.get("/subscription-inactive", headers={"X-Request-ID": request_id})

    assert response.status_code == 402
    assert response.json() == {
        "code": "SUBSCRIPTION_INACTIVE",
        "detail": "Paid camera features require an active subscription",
        "request_id": request_id,
    }


async def test_unmapped_code_fails_closed_without_exposing_message() -> None:
    """Error boundary requirement: unmapped coded errors become generic 500 responses."""
    request_id = new_ulid()
    client = AsyncClient(
        transport=ASGITransport(app=_test_app(), raise_app_exceptions=False),
        base_url="http://test",
    )

    async with client:
        response = await client.get("/unmapped", headers={"X-Request-ID": request_id})

    assert response.status_code == 500
    assert response.json() == {
        "code": "INTERNAL_ERROR",
        "detail": "An internal error occurred",
        "request_id": request_id,
    }
    assert "private backend diagnostic" not in response.text


async def test_runtime_error_is_generic_internal_error() -> None:
    """Error boundary requirement: internal failures never leak diagnostics."""
    request_id = new_ulid()
    client = AsyncClient(
        transport=ASGITransport(app=_test_app(), raise_app_exceptions=False),
        base_url="http://test",
    )

    async with client:
        response = await client.get("/runtime", headers={"X-Request-ID": request_id})

    assert response.status_code == 500
    assert response.json() == {
        "code": "INTERNAL_ERROR",
        "detail": "An internal error occurred",
        "request_id": request_id,
    }
    assert "secret_value" not in response.text


async def test_explicit_http_and_validation_errors_keep_bounded_responses() -> None:
    """Error boundary requirement: explicit HTTP and validation status codes survive."""
    client = AsyncClient(
        transport=ASGITransport(app=_test_app(), raise_app_exceptions=False),
        base_url="http://test",
    )

    async with client:
        unauthorized = await client.get("/unauthorized")
        invalid = await client.get("/validated?count=not-an-integer")

    assert unauthorized.status_code == 401
    assert unauthorized.json()["code"] == "UNAUTHORIZED"
    assert unauthorized.json()["detail"] == "Sign in is required"
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "VALIDATION"
    assert invalid.json()["detail"] == "The request is invalid"


@ring_behavior_suite(RingVerificationTag.ASSUMED)
async def test_unauthenticated_ring_link_returns_401() -> None:
    """Ring link boundary requirement: POST /link requires a verified session."""
    client = AsyncClient(
        transport=ASGITransport(app=_unauthenticated_link_app(), raise_app_exceptions=False),
        base_url="http://test",
    )
    async with client:
        response = await client.post(
            "/link",
            json={
                "time": 1,
                "nonce": "test",
                "home_id": "00000000-0000-4000-8000-000000000001",
                "camera_device_ids": ["camera-1"],
            },
        )

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


async def test_mcp_http_auth_failure_uses_shared_error_boundary(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """MCP HTTP boundary requirement: missing tokens use the shared envelope."""
    from pydantic import SecretStr
    from services.mcp.main import create_app as create_mcp_app
    from services.mcp.settings import Settings as McpSettings

    settings = McpSettings.model_validate(
        {
            "database_url": "postgresql://readonly@example.invalid/suresight",
            "write_database_url": "postgresql://readwrite@example.invalid/suresight",
            "app_alembic_head": "024_worker_job_traceparent",
            "app_origin": "https://app.example.invalid",
            "session_signing_key": suresight_test_keys.secret("http-error-boundary-session"),
            "invitation_token_encryption_keys": {
                1: SecretStr(suresight_test_keys.base64("http-error-boundary-invitation"))
            },
            "invitation_current_key_version": 1,
        }
    )
    app = create_mcp_app(settings, notification_providers={})
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        response = await client.post("/mcp", json={"jsonrpc": "2.0", "method": "initialize"})
    await app.state.camera_tool_runtime.whep_http_client.aclose()
    app.state.database_pools.close()

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"
    assert response.headers["X-Request-ID"] == response.json()["request_id"]
