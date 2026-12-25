"""Checks for the live staging email-code request guard."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from urllib.request import Request

import pytest
from scripts import check_staging_auth_email


class ResponseStub:
    status = 202

    def __enter__(self) -> ResponseStub:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


@contextmanager
def configured_staging_email(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    monkeypatch.setenv("SURESIGHT_STAGING_API_URL", "https://api.staging.suresight.app")
    monkeypatch.setenv("SURESIGHT_STAGING_TEST_EMAIL", "controlled@example.test")
    yield


def test_staging_auth_email_check_sends_only_to_staging_host_and_does_not_log_address(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: list[Request] = []

    def urlopen_stub(request: Request, timeout: int) -> ResponseStub:
        assert timeout == 15
        captured.append(request)
        return ResponseStub()

    monkeypatch.setattr(check_staging_auth_email, "urlopen", urlopen_stub)
    with configured_staging_email(monkeypatch):
        check_staging_auth_email.main()

    assert len(captured) == 1
    assert captured[0].full_url == "https://api.staging.suresight.app/auth/login"
    request_body = captured[0].data
    assert isinstance(request_body, bytes)
    assert json.loads(request_body) == {"email": "controlled@example.test"}
    output = capsys.readouterr().out
    assert "controlled@example.test" not in output
    assert "accepted" in output


def test_staging_auth_email_check_rejects_production_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SURESIGHT_STAGING_API_URL", "https://api.suresight.app")
    monkeypatch.setenv("SURESIGHT_STAGING_TEST_EMAIL", "controlled@example.test")

    with pytest.raises(SystemExit, match="restricted to the staging API host"):
        check_staging_auth_email.main()
