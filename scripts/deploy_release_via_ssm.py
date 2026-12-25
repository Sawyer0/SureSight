#!/usr/bin/env python3
"""Deploy an environment-specific release bundle through Systems Manager."""

from __future__ import annotations

import argparse
import json
import random
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_ACTIVE_STATUSES = frozenset({"Pending", "InProgress", "Delayed", "Cancelling"})
_FAILED_STATUSES = frozenset(
    {"Cancelled", "TimedOut", "DeliveryTimedOut", "Failed", "Undeliverable", "Terminated"}
)
_DEFAULT_TIMEOUT_SECONDS = 1200
_POLL_INTERVAL_SECONDS = 10
_TRANSIENT_STATUS_MARKERS = (
    "throttl",
    "requesttimeout",
    "request timeout",
    "serviceunavailable",
    "service unavailable",
    "internalerror",
    "internalservererror",
    "internal server error",
    "toomanyrequests",
    "requestlimitexceeded",
    "connection reset",
    "connection closed",
    "timed out",
)


class TransientCommandStatusError(RuntimeError):
    """A temporary AWS CLI failure while checking a running SSM command."""


def build_remote_command(
    environment: str,
    region: str,
    bucket: str,
    release_sha: str,
    project_id: str | None,
    identity_id: str | None,
) -> str:
    """Build the bounded release extraction and environment runtime command."""
    if environment not in {"staging", "production"}:
        raise ValueError("Environment must be staging or production")
    if not re.fullmatch(r"[0-9a-f]{40}", release_sha):
        raise ValueError("Release SHA must be a lowercase full commit SHA")
    if not bucket:
        raise ValueError("Release bucket is required")
    release_tag = f"sha-{release_sha}"
    release_dir = f"/opt/suresight-{environment}/releases/{release_tag}"
    bundle = f"/run/suresight-{environment}-{release_sha}.tar.gz"
    object_key = f"releases/{environment}/{release_sha}.tar.gz"
    runtime_script = f"{release_dir}/scripts/deploy_{environment}_runtime.sh"
    parts = [
        "set -euo pipefail",
        f"trap 'rm -f {shlex.quote(bundle)}' EXIT",
        f"install -d -o root -g root -m 0750 {shlex.quote(release_dir)}",
        (
            f"aws s3 cp {shlex.quote(f's3://{bucket}/{object_key}')} "
            f"{shlex.quote(bundle)} --only-show-errors"
        ),
        f"tar -xzf {shlex.quote(bundle)} -C {shlex.quote(release_dir)}",
        f"rm -f {shlex.quote(bundle)}",
    ]
    if environment == "staging":
        if not project_id or not identity_id:
            raise ValueError("Staging deploy requires Infisical project and identity IDs")
        runtime = (
            f"env INFISICAL_PROJECT_ID={shlex.quote(project_id)} "
            f"INFISICAL_MACHINE_IDENTITY_ID={shlex.quote(identity_id)} "
            f"bash {shlex.quote(runtime_script)} {shlex.quote(release_tag)}"
        )
    else:
        runtime = (
            f"AWS_REGION={shlex.quote(region)} bash {shlex.quote(runtime_script)} "
            f"{shlex.quote(release_tag)}"
        )
    parts.append(runtime)
    release_root = f"/opt/suresight-{environment}/releases"
    parts.append(
        f"find {shlex.quote(release_root)} -mindepth 1 -maxdepth 1 -type d "
        "-name 'sha-*' -printf '%T@ %p\\n' | sort -rn | tail -n +4 "
        "| cut -d' ' -f2- | while IFS= read -r old_release; "
        'do rm -rf -- "$old_release"; done'
    )
    return "\n".join(parts)


def command_status(command_id: str, instance_id: str, region: str) -> str | None:
    """Read only the SSM status and avoid printing remote command output."""
    result = subprocess.run(
        [
            "aws",
            "ssm",
            "get-command-invocation",
            "--command-id",
            command_id,
            "--instance-id",
            instance_id,
            "--region",
            region,
            "--query",
            "Status",
            "--output",
            "text",
            "--no-cli-pager",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        detail = f"{result.stderr}\n{result.stdout}".lower()
        if "invocationdoesnotexist" in detail:
            return None
        if any(marker in detail for marker in _TRANSIENT_STATUS_MARKERS):
            raise TransientCommandStatusError("AWS CLI status lookup failed temporarily")
        raise RuntimeError("Could not read the Systems Manager command status")
    status = result.stdout.strip()
    if not status or status == "None":
        return None
    return status


def wait_for_command(
    command_id: str,
    instance_id: str,
    region: str,
    timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
) -> int:
    """Poll a command to a terminal state with a finite deployment deadline."""
    deadline = time.monotonic() + timeout_seconds
    transient_attempt = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print(
                f"Systems Manager command {command_id} exceeded its bounded wait; "
                "the host command may still be running.",
                file=sys.stderr,
            )
            return 124
        try:
            status = command_status(command_id, instance_id, region)
        except (TransientCommandStatusError, subprocess.TimeoutExpired):
            transient_attempt += 1
            backoff = min(30.0, 2 ** min(transient_attempt - 1, 5))
            delay = min(backoff * random.uniform(0.5, 1.5), remaining)
            print(
                f"Temporary status lookup failure for Systems Manager command {command_id}; "
                f"retrying in {delay:.1f}s.",
                file=sys.stderr,
            )
            time.sleep(delay)
            continue
        except (OSError, RuntimeError) as error:
            print(
                f"Systems Manager status check failed for command {command_id}: {error}",
                file=sys.stderr,
            )
            return 1
        transient_attempt = 0
        if status == "Success":
            print("Systems Manager deployment completed successfully.")
            return 0
        if status in _FAILED_STATUSES:
            print(
                f"Systems Manager command {command_id} ended with status {status}.",
                file=sys.stderr,
            )
            return 1
        if status is not None and status not in _ACTIVE_STATUSES:
            print("Systems Manager returned an unknown command status.", file=sys.stderr)
            return 1
        time.sleep(min(_POLL_INTERVAL_SECONDS, remaining))


def send_command(
    region: str,
    instance_id: str,
    remote_command: str,
) -> str:
    """Send one safely quoted shell command to the selected EC2 instance."""
    with tempfile.TemporaryDirectory(prefix="suresight-ssm-") as temporary_directory:
        parameters_path = Path(temporary_directory) / "parameters.json"
        parameters_path.write_text(json.dumps({"commands": [remote_command]}), encoding="utf-8")
        result = subprocess.run(
            [
                "aws",
                "ssm",
                "send-command",
                "--instance-ids",
                instance_id,
                "--document-name",
                "AWS-RunShellScript",
                "--parameters",
                f"file://{parameters_path}",
                "--region",
                region,
                "--query",
                "Command.CommandId",
                "--output",
                "text",
                "--no-cli-pager",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    if result.returncode != 0:
        detail = result.stderr.strip()
        message = "Could not send the Systems Manager deployment command"
        if detail:
            message += f": {detail}"
        else:
            message += f" (AWS CLI exit code {result.returncode})"
        raise RuntimeError(message)
    command_id = result.stdout.strip()
    if not command_id or command_id == "None":
        raise RuntimeError("Systems Manager did not return a command ID")
    return command_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("staging", "production"), required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--release-bucket", required=True)
    parser.add_argument("--release-sha", required=True)
    parser.add_argument("--infisical-project-id")
    parser.add_argument("--infisical-identity-id")
    parser.add_argument("--timeout-seconds", type=int, default=_DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args()
    if len(args.release_sha) != 40 or any(c not in "0123456789abcdef" for c in args.release_sha):
        parser.error("--release-sha must be a lowercase full commit SHA")
    if args.timeout_seconds < 1:
        parser.error("--timeout-seconds must be positive")
    try:
        remote_command = build_remote_command(
            args.environment,
            args.region,
            args.release_bucket,
            args.release_sha,
            args.infisical_project_id,
            args.infisical_identity_id,
        )
        command_id = send_command(args.region, args.instance_id, remote_command)
    except subprocess.TimeoutExpired:
        print(
            "AWS CLI send-command timed out; SSM may still have accepted the deployment. "
            "Check the instance command history before retrying.",
            file=sys.stderr,
        )
        return 1
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Could not start the Systems Manager deployment: {error}", file=sys.stderr)
        return 1
    return wait_for_command(command_id, args.instance_id, args.region, args.timeout_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
