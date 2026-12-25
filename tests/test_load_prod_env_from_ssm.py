"""Production environment loader tests linked to ring-passwordless-linking review."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from scripts import load_prod_env_from_ssm as loader


def _ssm_payload() -> dict[str, object]:
    """Build a complete synthetic SSM response without real credentials."""
    values = dict.fromkeys(loader.REQUIRED_PARAMETERS, "synthetic-value")
    values["SURESIGHT_IMAGE_TAG"] = "sha-" + "a" * 40
    values["AWS_BEARER_TOKEN_BEDROCK"] = "synthetic-bedrock-bearer-token"
    return {
        "Parameters": [
            {"Name": f"/suresight/production/{key}", "Value": value}
            for key, value in sorted(values.items())
        ]
    }


def _run_ssm_stub(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=0, stdout=json.dumps(_ssm_payload()), stderr=""
    )


def test_loader_writes_bedrock_bearer_to_runtime_env_and_pins_tag_separately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The optional Bedrock token is forwarded without mixing in the image tag."""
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
    monkeypatch.setattr(
        loader.subprocess,
        "run",
        _run_ssm_stub,
    )

    assert loader.main() == 0

    runtime_contents = runtime_env.read_text(encoding="utf-8")
    tag_contents = image_tag_env.read_text(encoding="utf-8")
    assert "AWS_BEARER_TOKEN_BEDROCK='synthetic-bedrock-bearer-token'" in runtime_contents
    assert "SURESIGHT_IMAGE_TAG" not in runtime_contents
    assert tag_contents == "SURESIGHT_IMAGE_TAG='sha-" + "a" * 40 + "'\n"
    assert stat.S_IMODE(runtime_env.stat().st_mode) == 0o600
    assert stat.S_IMODE(image_tag_env.stat().st_mode) == 0o600
    assert "synthetic-bedrock-bearer-token" not in capsys.readouterr().out
