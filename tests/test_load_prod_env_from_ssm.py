"""Production environment loader tests for runtime and approved image tags."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from scripts import load_prod_env_from_ssm


def parameter_payload(
    *, include_image_tag: bool, include_bedrock_token: bool = False
) -> dict[str, Any]:
    parameters = [
        {"Name": f"/suresight/production/{key}", "Value": f"value-{key}"}
        for key in sorted(load_prod_env_from_ssm.REQUIRED_PARAMETERS)
        if key != "SURESIGHT_IMAGE_TAG"
    ]
    if include_image_tag:
        parameters.append(
            {
                "Name": "/suresight/production/SURESIGHT_IMAGE_TAG",
                "Value": "sha-" + "a" * 40,
            }
        )
    if include_bedrock_token:
        parameters.append(
            {
                "Name": "/suresight/production/AWS_BEARER_TOKEN_BEDROCK",
                "Value": "synthetic-bedrock-bearer-token",
            }
        )
    return {"Parameters": parameters}


def test_parse_parameters_allows_first_promotion_without_preseeded_tag() -> None:
    values = load_prod_env_from_ssm.parse_parameters(
        parameter_payload(include_image_tag=False),
        "/suresight/production",
        "sha-" + "b" * 40,
    )

    assert values["SURESIGHT_IMAGE_TAG"] == "sha-" + "b" * 40


def test_parse_parameters_replaces_an_existing_tag_with_the_approved_tag() -> None:
    payload = parameter_payload(include_image_tag=True)
    payload["Parameters"][-1]["Value"] = "stale-or-invalid"

    values = load_prod_env_from_ssm.parse_parameters(
        payload,
        "/suresight/production",
        "sha-" + "c" * 40,
    )

    assert values["SURESIGHT_IMAGE_TAG"] == "sha-" + "c" * 40


@pytest.mark.parametrize("tag", ["latest", "sha-" + "A" * 40, "sha-" + "a" * 39])
def test_parse_parameters_rejects_an_invalid_image_tag_override(tag: str) -> None:
    with pytest.raises(ValueError, match="Image tag override"):
        load_prod_env_from_ssm.parse_parameters(
            parameter_payload(include_image_tag=False),
            "/suresight/production",
            tag,
        )


def test_loader_writes_bedrock_value_and_approved_tag_to_separate_private_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_env = tmp_path / "production.env"
    image_tag_env = tmp_path / "image-tag.env"
    approved_tag = "sha-" + "d" * 40
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "load_prod_env_from_ssm.py",
            "--path",
            "/suresight/production",
            "--region",
            "us-east-1",
            "--output",
            str(runtime_env),
            "--image-tag-output",
            str(image_tag_env),
            "--image-tag",
            approved_tag,
        ],
    )

    def fake_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                parameter_payload(include_image_tag=False, include_bedrock_token=True)
            ),
            stderr="",
        )

    monkeypatch.setattr(load_prod_env_from_ssm.subprocess, "run", fake_run)

    assert load_prod_env_from_ssm.main() == 0

    runtime_contents = runtime_env.read_text(encoding="utf-8")
    tag_contents = image_tag_env.read_text(encoding="utf-8")
    assert "AWS_BEARER_TOKEN_BEDROCK='synthetic-bedrock-bearer-token'" in runtime_contents
    assert "SURESIGHT_IMAGE_TAG" not in runtime_contents
    assert tag_contents == f"SURESIGHT_IMAGE_TAG='{approved_tag}'\n"
    assert stat.S_IMODE(runtime_env.stat().st_mode) == 0o600
    assert stat.S_IMODE(image_tag_env.stat().st_mode) == 0o600
    assert "SURESIGHT_API_TURNSTILE_SECRET_KEY" in load_prod_env_from_ssm.REQUIRED_PARAMETERS
    assert {
        "SURESIGHT_API_WAITLIST_ORIGIN",
        "SURESIGHT_API_WAITLIST_TRUSTED_PROXIES",
        "SURESIGHT_API_WAITLIST_EMAIL_DAILY_CAP",
    } <= load_prod_env_from_ssm.OPTIONAL_PARAMETERS
    assert "synthetic-bedrock-bearer-token" not in capsys.readouterr().out


def test_loader_writes_stored_tag_separately_when_no_override_is_supplied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime_env = tmp_path / "production.env"
    image_tag_env = tmp_path / "image-tag.env"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "load_prod_env_from_ssm.py",
            "--path",
            "/suresight/production",
            "--region",
            "us-east-1",
            "--output",
            str(runtime_env),
            "--image-tag-output",
            str(image_tag_env),
        ],
    )

    def fake_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(parameter_payload(include_image_tag=True)),
            stderr="",
        )

    monkeypatch.setattr(load_prod_env_from_ssm.subprocess, "run", fake_run)

    assert load_prod_env_from_ssm.main() == 0
    assert "SURESIGHT_IMAGE_TAG" not in runtime_env.read_text(encoding="utf-8")
    assert image_tag_env.read_text(encoding="utf-8") == (
        "SURESIGHT_IMAGE_TAG='sha-" + "a" * 40 + "'\n"
    )


def test_main_rejects_an_invalid_override_before_fetching_parameters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "load_prod_env_from_ssm.py",
            "--path",
            "/suresight/production",
            "--region",
            "us-east-1",
            "--output",
            str(tmp_path / "production.env"),
            "--image-tag-output",
            str(tmp_path / "image-tag.env"),
            "--image-tag",
            "latest",
        ],
    )

    with pytest.raises(SystemExit) as error:
        load_prod_env_from_ssm.main()

    assert error.value.code == 2
