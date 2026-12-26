"""Unit tests for waitlist settings, scoped proxy IP, Turnstile, tokens, and CORS."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from urllib.error import URLError

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from services.api.settings import Settings
from services.api.waitlist_security import (
    WaitlistCorsMiddleware,
    issue_noop_survey_token,
    verify_noop_survey_token,
    verify_turnstile_token,
    waitlist_client_ip,
    waitlist_token_digest,
)
from starlette.requests import Request


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql://example:example@127.0.0.1:5432/test_db",
        "app_alembic_head": "048_ring_activation_lease",
        "app_env": "test",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _request_with_headers(host: str, headers: dict[str, str] | None = None) -> Request:
    raw_headers = [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in (headers or {}).items()
    ]
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/waitlist",
            "headers": raw_headers,
            "client": (host, 12345),
        }
    )


def test_waitlist_settings_validate_origin_proxies_cap_and_prod_turnstile() -> None:
    configured = _settings(
        waitlist_origin="https://suresight.app/",
        waitlist_trusted_proxies="10.0.0.0/8, 172.16.0.1",
        waitlist_email_daily_cap=250,
    )
    assert configured.waitlist_origin == "https://suresight.app"
    assert configured.waitlist_trusted_proxy_networks == (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.1/32"),
    )

    local = _settings(waitlist_origin="http://127.0.0.1:4173", waitlist_trusted_proxies="")
    assert local.waitlist_origin == "http://127.0.0.1:4173"
    assert local.waitlist_trusted_proxy_networks == ()

    empty = _settings(waitlist_origin="", turnstile_secret_key="")
    assert empty.waitlist_origin is None
    assert empty.turnstile_secret_key is None

    with pytest.raises(ValidationError):
        _settings(waitlist_origin="http://suresight.app")
    with pytest.raises(ValidationError):
        _settings(waitlist_origin="https://suresight.app/subpath")
    with pytest.raises(ValidationError):
        _settings(waitlist_email_daily_cap=0)
    with pytest.raises(ValidationError):
        _settings(waitlist_trusted_proxies="not-a-cidr")
    with pytest.raises(ValidationError, match="SURESIGHT_API_TURNSTILE_SECRET_KEY"):
        _settings(
            app_env="production",
            otlp_endpoint="https://otlp.example.test",
            turnstile_secret_key=None,
        )

    prod = _settings(
        app_env="production",
        otlp_endpoint="https://otlp.example.test",
        turnstile_secret_key=SecretStr("secret-value"),
    )
    assert prod.turnstile_secret_key is not None


def test_waitlist_client_ip_trusts_forwarded_headers_only_from_configured_proxy() -> None:
    trusted = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.18.0.0/16"))

    cf_req = _request_with_headers(
        "10.1.2.3",
        {"CF-Connecting-IP": "198.51.100.7", "X-Forwarded-For": "203.0.113.9, 10.1.2.3"},
    )
    assert waitlist_client_ip(cf_req, trusted) == "198.51.100.7"

    xff_req = _request_with_headers(
        "172.18.0.5",
        {"CF-Connecting-IP": "invalid", "X-Forwarded-For": "198.51.100.1, 203.0.113.8, 172.18.0.2"},
    )
    assert waitlist_client_ip(xff_req, trusted) == "203.0.113.8"

    spoofed_req = _request_with_headers(
        "203.0.113.44",
        {"CF-Connecting-IP": "198.51.100.99", "X-Forwarded-For": "198.51.100.88"},
    )
    assert waitlist_client_ip(spoofed_req, trusted) == "203.0.113.44"
    assert waitlist_client_ip(cf_req, ()) == "10.1.2.3"


def test_verify_turnstile_token_fails_closed_with_bounded_timeout() -> None:
    captured_timeouts: list[float] = []

    def ok_post(_url: str, _headers: dict[str, str], _body: bytes, timeout: float) -> bytes:
        captured_timeouts.append(timeout)
        return b'{"success": true}'

    assert verify_turnstile_token(
        "tok", "sec", "198.51.100.1", timeout_seconds=12.0, post_fn=ok_post
    )
    assert captured_timeouts == [5.0]

    assert not verify_turnstile_token(None, "sec", "198.51.100.1", post_fn=ok_post)
    assert not verify_turnstile_token("   ", "sec", "198.51.100.1", post_fn=ok_post)

    def reject_post(_url: str, _headers: dict[str, str], _body: bytes, _timeout: float) -> bytes:
        return b'{"success": false}'

    assert not verify_turnstile_token("tok", "sec", "198.51.100.1", post_fn=reject_post)

    def truthy_string_post(
        _url: str, _headers: dict[str, str], _body: bytes, _timeout: float
    ) -> bytes:
        return b'{"success": "true"}'

    assert not verify_turnstile_token("tok", "sec", "198.51.100.1", post_fn=truthy_string_post)

    def timeout_post(_url: str, _headers: dict[str, str], _body: bytes, _timeout: float) -> bytes:
        raise URLError("timeout")

    assert not verify_turnstile_token("tok", "sec", "198.51.100.1", post_fn=timeout_post)

    def bad_json_post(_url: str, _headers: dict[str, str], _body: bytes, _timeout: float) -> bytes:
        return b"not-json"

    assert not verify_turnstile_token("tok", "sec", "198.51.100.1", post_fn=bad_json_post)

    def hostname_action_post(
        _url: str, _headers: dict[str, str], _body: bytes, _timeout: float
    ) -> bytes:
        return b'{"success": true, "hostname": "suresight.app", "action": "waitlist"}'

    assert verify_turnstile_token(
        "tok",
        "sec",
        "198.51.100.1",
        post_fn=hostname_action_post,
        expected_hostname="suresight.app",
        expected_action="waitlist",
    )
    assert not verify_turnstile_token(
        "tok",
        "sec",
        "198.51.100.1",
        post_fn=hostname_action_post,
        expected_hostname="evil.example",
    )
    assert not verify_turnstile_token(
        "tok",
        "sec",
        "198.51.100.1",
        post_fn=hostname_action_post,
        expected_action="other",
    )


def test_noop_survey_tokens_and_purpose_digests() -> None:
    key = b"a" * 32
    other_key = b"b" * 32
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    token = issue_noop_survey_token(key, now)

    assert verify_noop_survey_token(key, token, now + timedelta(hours=1))
    assert not verify_noop_survey_token(key, token, now + timedelta(hours=25))
    assert not verify_noop_survey_token(other_key, token, now)
    assert not verify_noop_survey_token(key, f"{token}x", now)

    survey_digest = waitlist_token_digest(key, "survey", "same-token")
    unsubscribe_digest = waitlist_token_digest(key, "unsubscribe", "same-token")
    assert survey_digest != unsubscribe_digest


def test_waitlist_cors_middleware_is_isolated_and_non_credentialed() -> None:
    app = FastAPI()
    app.add_middleware(WaitlistCorsMiddleware, waitlist_origin="https://suresight.app")

    @app.post("/waitlist")
    def join() -> dict[str, str]:
        return {"status": "joined"}

    @app.get("/auth/me")
    def me() -> dict[str, str]:
        return {"ok": "yes"}

    client = TestClient(app)

    preflight = client.options("/waitlist", headers={"Origin": "https://suresight.app"})
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "https://suresight.app"
    assert preflight.headers["access-control-allow-methods"] == "POST, PATCH, OPTIONS"
    assert preflight.headers["access-control-allow-headers"] == "Accept, Content-Type"
    assert "access-control-allow-credentials" not in preflight.headers

    posted = client.post("/waitlist", headers={"Origin": "https://suresight.app"})
    assert posted.status_code == 200
    assert posted.headers["access-control-allow-origin"] == "https://suresight.app"
    assert "access-control-allow-credentials" not in posted.headers

    foreign = client.options("/waitlist", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in foreign.headers

    auth_preflight = client.options("/auth/me", headers={"Origin": "https://suresight.app"})
    assert "access-control-allow-origin" not in auth_preflight.headers
    assert auth_preflight.status_code in {405, 404}
