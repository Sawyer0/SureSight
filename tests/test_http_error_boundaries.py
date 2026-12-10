"""FastAPI error-boundary tests for the error-boundaries OpenSpec requirement."""

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from suresight_core.domain.errors import SureSightError
from suresight_core.http.error_boundaries import register_fastapi_error_boundaries
from suresight_core.jobs.ids import new_ulid


def _test_app() -> FastAPI:
    app = FastAPI()
    register_fastapi_error_boundaries(app)

    @app.get("/coded")
    async def coded_error() -> None:
        raise SureSightError("RING_UNAVAILABLE", "Ring is temporarily unavailable")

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
