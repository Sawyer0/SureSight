"""Checks bounded Systems Manager deployment polling behavior."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest
from scripts import deploy_release_via_ssm


def test_build_remote_command_rejects_invalid_direct_inputs() -> None:
    with pytest.raises(ValueError, match="Environment"):
        deploy_release_via_ssm.build_remote_command(
            "other", "us-east-1", "bucket", "a" * 40, None, None
        )
    with pytest.raises(ValueError, match="Release SHA"):
        deploy_release_via_ssm.build_remote_command(
            "production", "us-east-1", "bucket", "latest", None, None
        )


def test_build_remote_command_cleans_bundle_on_failure_and_prunes_old_releases() -> None:
    command = deploy_release_via_ssm.build_remote_command(
        "production", "us-east-1", "bucket", "a" * 40, None, None
    )

    assert "trap 'rm -f /run/suresight-production-" in command
    assert "find /opt/suresight-production/releases" in command
    assert "tail -n +4" in command


def test_command_status_treats_invocation_does_not_exist_as_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run_missing_invocation(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=255,
            stdout="",
            stderr="An error occurred (InvocationDoesNotExist) while waiting",
        )

    monkeypatch.setattr(
        deploy_release_via_ssm.subprocess,
        "run",
        run_missing_invocation,
    )

    assert deploy_release_via_ssm.command_status("cmd-1", "i-1", "us-east-1") is None


def test_wait_for_command_retries_missing_invocation_and_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statuses: list[str | None] = [None, "Success"]
    sleeps: list[float] = []

    def next_status(_command_id: str, _instance_id: str, _region: str) -> str | None:
        return statuses.pop(0)

    monkeypatch.setattr(
        deploy_release_via_ssm,
        "command_status",
        next_status,
    )
    monkeypatch.setattr(deploy_release_via_ssm.time, "sleep", sleeps.append)

    assert deploy_release_via_ssm.wait_for_command("cmd-2", "i-2", "us-east-1") == 0
    assert len(sleeps) == 1


def test_wait_for_command_retries_a_transient_status_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    results: list[object] = [
        deploy_release_via_ssm.TransientCommandStatusError("transient"),
        "Success",
    ]
    sleeps: list[float] = []

    def status(*_args: object) -> str:
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        assert isinstance(result, str)
        return result

    monkeypatch.setattr(deploy_release_via_ssm, "command_status", status)
    monkeypatch.setattr(deploy_release_via_ssm.time, "sleep", sleeps.append)

    def fixed_jitter(_lower: float, _upper: float) -> float:
        return 1.0

    monkeypatch.setattr(deploy_release_via_ssm.random, "uniform", fixed_jitter)

    assert deploy_release_via_ssm.wait_for_command("cmd-3", "i-3", "us-east-1") == 0
    assert sleeps == [1.0]


def test_wait_for_command_resets_transient_backoff_after_a_successful_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    results: list[object] = [
        deploy_release_via_ssm.TransientCommandStatusError("transient"),
        "InProgress",
        deploy_release_via_ssm.TransientCommandStatusError("transient"),
        "Success",
    ]
    sleeps: list[float] = []

    def status(*_args: object) -> str:
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        assert isinstance(result, str)
        return result

    def fixed_jitter(_lower: float, _upper: float) -> float:
        return 1.0

    monkeypatch.setattr(deploy_release_via_ssm, "command_status", status)
    monkeypatch.setattr(deploy_release_via_ssm.time, "sleep", sleeps.append)
    monkeypatch.setattr(deploy_release_via_ssm.random, "uniform", fixed_jitter)

    assert deploy_release_via_ssm.wait_for_command("cmd-reset", "i-3", "us-east-1") == 0
    poll_interval = deploy_release_via_ssm._POLL_INTERVAL_SECONDS  # pyright: ignore[reportPrivateUsage]
    assert sleeps == [1.0, poll_interval, 1.0]


def test_wait_for_command_reports_id_on_timeout_and_terminal_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        deploy_release_via_ssm.wait_for_command(
            "cmd-timeout", "i-4", "us-east-1", timeout_seconds=0
        )
        == 124
    )
    assert "cmd-timeout" in capsys.readouterr().err

    def failed_status(_command_id: str, _instance_id: str, _region: str) -> str:
        return "Failed"

    monkeypatch.setattr(deploy_release_via_ssm, "command_status", failed_status)
    assert deploy_release_via_ssm.wait_for_command("cmd-failed", "i-4", "us-east-1") == 1
    assert "cmd-failed" in capsys.readouterr().err


def test_send_command_has_a_finite_subprocess_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []

    def run(*_args: object, **kwargs: object) -> SimpleNamespace:
        captured.append(kwargs)
        return SimpleNamespace(returncode=0, stdout="cmd-4", stderr="")

    monkeypatch.setattr(deploy_release_via_ssm.subprocess, "run", run)

    assert deploy_release_via_ssm.send_command("us-east-1", "i-5", "true") == "cmd-4"
    assert captured[0]["timeout"] == 60


def test_send_command_timeout_is_not_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def timeout(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired("aws ssm send-command", 60)

    monkeypatch.setattr(deploy_release_via_ssm.subprocess, "run", timeout)

    with pytest.raises(subprocess.TimeoutExpired):
        deploy_release_via_ssm.send_command("us-east-1", "i-6", "true")


def test_main_rejects_an_invalid_release_sha_before_sending_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "deploy_release_via_ssm.py",
            "--environment",
            "production",
            "--region",
            "us-east-1",
            "--instance-id",
            "i-7",
            "--release-bucket",
            "release-bucket",
            "--release-sha",
            "latest",
        ],
    )

    with pytest.raises(SystemExit) as error:
        deploy_release_via_ssm.main()

    assert error.value.code == 2
