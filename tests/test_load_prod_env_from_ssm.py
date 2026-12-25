"""Checks production image-tag bootstrap behavior without AWS access."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from scripts import load_prod_env_from_ssm


def parameter_payload(*, include_image_tag: bool) -> dict[str, Any]:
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


def test_main_writes_the_approved_tag_into_the_private_environment_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def successful_fetch(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(parameter_payload(include_image_tag=False)),
        )

    monkeypatch.setattr(load_prod_env_from_ssm.subprocess, "run", successful_fetch)
    output_path = tmp_path / "production.env"
    tag = "sha-" + "d" * 40
    monkeypatch.setattr(
        "sys.argv",
        [
            "load_prod_env_from_ssm.py",
            "--path",
            "/suresight/production",
            "--region",
            "us-east-1",
            "--output",
            str(output_path),
            "--image-tag",
            tag,
        ],
    )

    assert load_prod_env_from_ssm.main() == 0
    assert f"SURESIGHT_IMAGE_TAG='{tag}'" in output_path.read_text(encoding="utf-8")
    assert output_path.stat().st_mode & 0o777 == 0o600


def test_main_rejects_an_invalid_override_before_fetching_parameters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "load_prod_env_from_ssm.py",
            "--path",
            "/suresight/production",
            "--region",
            "us-east-1",
            "--output",
            str(tmp_path / "production.env"),
            "--image-tag",
            "latest",
        ],
    )

    with pytest.raises(SystemExit) as error:
        load_prod_env_from_ssm.main()

    assert error.value.code == 2
