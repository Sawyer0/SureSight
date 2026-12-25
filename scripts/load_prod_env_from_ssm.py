#!/usr/bin/env python3
"""Write the production Compose environment from Parameter Store without printing values."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

REQUIRED_PARAMETERS = frozenset(
    {
        "AWS_REGION",
        "DATABASE_URL_DIRECT",
        "SURESIGHT_AGENT_BEDROCK_MODEL_ID",
        "SURESIGHT_AGENT_DATABASE_URL",
        "SURESIGHT_AGENT_DATABASE_URL_DIRECT",
        "SURESIGHT_AGENT_INTERNAL_TOKEN",
        "SURESIGHT_API_ACCOUNT_PURGE_DATABASE_URL",
        "SURESIGHT_API_APP_ORIGIN",
        "SURESIGHT_API_DATABASE_URL",
        "SURESIGHT_API_LANGGRAPH_DATABASE_URL",
        "SURESIGHT_API_TURNSTILE_SECRET_KEY",
        "SURESIGHT_API_WEB_SESSION_SIGNING_KEY",
        "SURESIGHT_APP_ALEMBIC_HEAD",
        "SURESIGHT_EMAIL_PROVIDER",
        "SURESIGHT_IMAGE_TAG",
        "SURESIGHT_LIVE_VIEW_SIGNING_KEY",
        "SURESIGHT_MEDIA_S3_BUCKET",
        "SURESIGHT_MCP_DATABASE_URL",
        "SURESIGHT_MCP_SESSION_SIGNING_KEY",
        "SURESIGHT_MCP_WRITE_DATABASE_URL",
        "SURESIGHT_OTLP_ENDPOINT",
        "SURESIGHT_OTLP_HEADERS",
        "SURESIGHT_RESEND_API_KEY",
        "SURESIGHT_RESEND_FROM",
        "SURESIGHT_RESEND_WEBHOOK_SECRET",
        "SURESIGHT_RING_APP_NAME",
        "SURESIGHT_RING_APP_VERSION",
        "SURESIGHT_RING_APPSTORE_HMAC_KEY",
        "SURESIGHT_RING_CURRENT_KEY_VERSION",
        "SURESIGHT_RING_HARDWARE_ID",
        "SURESIGHT_RING_OAUTH_CLIENT_ID",
        "SURESIGHT_RING_OAUTH_CLIENT_SECRET",
        "SURESIGHT_RING_TOKEN_ENCRYPTION_KEYS",
        "SURESIGHT_RING_WEBHOOK_SIGNING_KEY",
        "SURESIGHT_TEXT_ENABLED",
        "SURESIGHT_VAPID_PRIVATE_KEY_PEM",
        "SURESIGHT_VAPID_PUBLIC_KEY",
        "SURESIGHT_VAPID_SUBJECT",
        "SURESIGHT_WEATHER_USER_AGENT",
        "SURESIGHT_VISION_BEDROCK_ENABLED",
        "SURESIGHT_VISION_LIVE_TRANSPORT_VERIFIED",
        "SURESIGHT_WORKER_DATABASE_URL",
        "SURESIGHT_WORKER_ADMIN_OPERATOR_TOKEN",
    }
)

OPTIONAL_PARAMETERS = frozenset(
    {
        "SURESIGHT_ALEXA_EVENT_GATEWAY_URL",
        "SURESIGHT_ALEXA_LWA_CLIENT_ID",
        "SURESIGHT_ALEXA_LWA_CLIENT_SECRET",
        "SURESIGHT_ALEXA_SMART_HOME_BRIDGE_SECRET",
        "SURESIGHT_ALEXA_SMART_HOME_SKILL_ID",
        "SURESIGHT_ALEXA_TOKEN_KEYS",
        "SURESIGHT_AGENT_BEDROCK_FALLBACK_MODEL_ID",
        "AWS_BEARER_TOKEN_BEDROCK",
        "SURESIGHT_RING_STATIC_EGRESS_PROXY_URL",
        "SURESIGHT_LOG_LEVEL",
        "SURESIGHT_VISION_BEDROCK_MODEL_ID",
        "SURESIGHT_VISION_STREAM_PROTOCOL",
        "SURESIGHT_API_WAITLIST_ORIGIN",
        "SURESIGHT_API_WAITLIST_TRUSTED_PROXIES",
        "SURESIGHT_API_WAITLIST_EMAIL_DAILY_CAP",
    }
)
ALLOWED_PARAMETERS = REQUIRED_PARAMETERS | OPTIONAL_PARAMETERS
PARAMETER_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
IMAGE_TAG_PATTERN = re.compile(r"^sha-[0-9a-f]{40}$")


def parse_parameters(
    payload: Any,
    parameter_path: str,
    image_tag_override: str | None = None,
) -> dict[str, str]:
    if image_tag_override is not None and not IMAGE_TAG_PATTERN.fullmatch(image_tag_override):
        raise ValueError(
            "Image tag override must be sha- followed by 40 lowercase hexadecimal characters"
        )
    parameters = (
        cast(dict[str, object], payload).get("Parameters") if isinstance(payload, dict) else None
    )
    if not isinstance(parameters, list):
        raise ValueError("SSM response did not contain a Parameters list")

    prefix = parameter_path.rstrip("/") + "/"
    result: dict[str, str] = {}
    unknown: set[str] = set()
    for parameter in cast(list[object], parameters):
        key, value = _parse_parameter(
            parameter,
            prefix,
            validate_image_tag=image_tag_override is None,
        )
        if key not in ALLOWED_PARAMETERS:
            unknown.add(key)
            continue
        if key in result:
            raise ValueError("SSM returned duplicate parameter names")
        result[key] = value

    if unknown:
        raise ValueError("SSM path contains unsupported parameters: " + ", ".join(sorted(unknown)))
    required = REQUIRED_PARAMETERS
    if image_tag_override is not None:
        required = required - {"SURESIGHT_IMAGE_TAG"}
    missing = required - result.keys()
    if missing:
        raise ValueError("SSM path is missing required parameters: " + ", ".join(sorted(missing)))
    if image_tag_override is not None:
        result["SURESIGHT_IMAGE_TAG"] = image_tag_override
    return result


def _parse_parameter(
    parameter: object,
    prefix: str,
    *,
    validate_image_tag: bool = True,
) -> tuple[str, str]:
    if not isinstance(parameter, Mapping):
        raise ValueError("SSM response contained an invalid parameter entry")
    typed_parameter = cast(Mapping[str, object], parameter)
    name = typed_parameter.get("Name")
    value = typed_parameter.get("Value")
    if not isinstance(name, str) or not name.startswith(prefix):
        raise ValueError("SSM returned a parameter outside the requested path")
    key = name[len(prefix) :]
    if not PARAMETER_KEY_PATTERN.fullmatch(key):
        raise ValueError("SSM parameter names must end with a single environment variable name")
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("SSM returned an invalid environment value")
    if (
        validate_image_tag
        and key == "SURESIGHT_IMAGE_TAG"
        and not IMAGE_TAG_PATTERN.fullmatch(value)
    ):
        raise ValueError("SURESIGHT_IMAGE_TAG must be an immutable full commit SHA tag")
    return key, value


def _dotenv_value(value: str) -> str:
    if "\0" in value:
        raise ValueError("environment values cannot contain NUL bytes")
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _write_private_env_file(values: dict[str, str], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    contents = "".join(f"{key}={_dotenv_value(value)}\n" for key, value in sorted(values.items()))
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(file_descriptor, 0o600)
        with os.fdopen(file_descriptor, "w", encoding="utf-8", newline="") as env_file:
            env_file.write(contents)
            env_file.flush()
            os.fsync(env_file.fileno())
        os.replace(temporary_path, output)
        os.chmod(output, 0o600)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", required=True, help="SSM Parameter Store path")
    parser.add_argument("--region", required=True, help="AWS region containing the parameters")
    parser.add_argument("--output", required=True, type=Path, help="Destination .env file")
    parser.add_argument(
        "--image-tag-output",
        required=True,
        type=Path,
        help="Separate Compose env file for the per-release image tag",
    )
    parser.add_argument(
        "--image-tag",
        help="Immutable image tag for this promotion, overriding the stored tag while loading",
    )
    args = parser.parse_args()
    if not args.path.startswith("/") or args.path == "/":
        parser.error("--path must be a non-root absolute Parameter Store path")
    if args.output.resolve() == args.image_tag_output.resolve():
        parser.error("--output and --image-tag-output must name different files")
    if args.image_tag is not None and not IMAGE_TAG_PATTERN.fullmatch(args.image_tag):
        parser.error("--image-tag must be sha- followed by 40 lowercase hexadecimal characters")

    command = [
        "aws",
        "ssm",
        "get-parameters-by-path",
        "--path",
        args.path,
        "--recursive",
        "--with-decryption",
        "--region",
        args.region,
        "--output",
        "json",
        "--no-cli-pager",
    ]
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        print(
            f"SSM parameter retrieval failed (aws exit code {result.returncode})",
            file=sys.stderr,
        )
        return result.returncode or 1

    try:
        values = parse_parameters(json.loads(result.stdout), args.path, args.image_tag)
        image_tag = values.pop("SURESIGHT_IMAGE_TAG")
        _write_private_env_file(values, args.output)
        _write_private_env_file({"SURESIGHT_IMAGE_TAG": image_tag}, args.image_tag_output)
    except (json.JSONDecodeError, OSError, ValueError) as error:
        print(f"Could not write production environment file: {error}", file=sys.stderr)
        return 1

    print(
        f"Wrote {len(values)} application parameters to {args.output} and the image tag to "
        f"{args.image_tag_output}; both files have mode 0600"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
