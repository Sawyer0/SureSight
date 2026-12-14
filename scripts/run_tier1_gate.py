"""Run the Tier 1 PR checks and enforce the rolling duration budget."""

from __future__ import annotations

import base64
import io
import json
import math
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import cast
from zipfile import BadZipFile, ZipFile

from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "apps" / "web"


def _test_database_url(role: str, database: str, host: str, port: int) -> str:
    return (
        make_url("postgresql://")
        .set(username=role, host=host, port=port, database=database)
        .render_as_string(hide_password=False)
    )


def _test_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment.pop("APP_ENV", None)
    host = environment.get("SURESIGHT_TEST_POSTGRES_HOST")
    port_value = environment.get("SURESIGHT_TEST_POSTGRES_PORT")
    if not host or not port_value:
        raise RuntimeError(
            "SURESIGHT_TEST_POSTGRES_HOST and SURESIGHT_TEST_POSTGRES_PORT are required"
        )
    try:
        port = int(port_value)
    except ValueError as error:
        raise RuntimeError("SURESIGHT_TEST_POSTGRES_PORT must be an integer") from error
    if not 1 <= port <= 65535:
        raise RuntimeError("SURESIGHT_TEST_POSTGRES_PORT must be between 1 and 65535")
    random_key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    maintenance_database_url = _test_database_url("postgres", "postgres", host, port)
    test_admin_url = _test_database_url("suresight_test_admin", "postgres", host, port)
    migrator_url = _test_database_url("suresight_migrator", "postgres", host, port)
    readwrite_url = _test_database_url("suresight_rw", "postgres", host, port)
    readonly_url = _test_database_url("suresight_ro", "postgres", host, port)
    langgraph_url = _test_database_url("langgraph_rw", "postgres", host, port)
    environment.update(
        {
            "SURESIGHT_API_AGENT_INTERNAL_URL": "http://localhost",
            "SURESIGHT_API_APP_ORIGIN": "http://localhost",
            "SURESIGHT_AGENT_INTERNAL_TOKEN": secrets.token_hex(32),
            "SURESIGHT_API_AGENT_INTERNAL_TOKEN": secrets.token_hex(32),
            "SURESIGHT_WORKER_AGENT_INTERNAL_TOKEN": secrets.token_hex(32),
            "SURESIGHT_WORKER_ADMIN_OPERATOR_TOKEN": secrets.token_hex(32),
            "SURESIGHT_LIVE_VIEW_SIGNING_KEY": secrets.token_hex(32),
            "SURESIGHT_MCP_SESSION_SIGNING_KEY": secrets.token_hex(32),
            "SURESIGHT_RING_APPSTORE_HMAC_KEY": secrets.token_hex(32),
            "SURESIGHT_RING_WEBHOOK_SIGNING_KEY": secrets.token_hex(32),
            "SURESIGHT_RING_OAUTH_CLIENT_ID": secrets.token_hex(16),
            "SURESIGHT_RING_OAUTH_CLIENT_SECRET": secrets.token_hex(32),
            "SURESIGHT_RING_APP_NAME": "SureSight",
            "SURESIGHT_RING_APP_VERSION": "0.1.0",
            "SURESIGHT_RING_CURRENT_KEY_VERSION": "1",
            "SURESIGHT_RING_HARDWARE_ID": "00000000-0000-4000-8000-000000000000",
            "SURESIGHT_RING_TOKEN_ENCRYPTION_KEYS": json.dumps({"1": random_key}),
            "SURESIGHT_TEST_SUPERUSER_DATABASE_URL": maintenance_database_url,
            "SURESIGHT_TEST_ADMIN_DATABASE_URL": test_admin_url,
            "SURESIGHT_TEST_MIGRATOR_DATABASE_URL": migrator_url,
            "SURESIGHT_TEST_LANGGRAPH_DATABASE_URL": langgraph_url,
            "SURESIGHT_TEST_RW_DATABASE_URL": readwrite_url,
            "SURESIGHT_TEST_RO_DATABASE_URL": readonly_url,
            "SURESIGHT_TEST_DATABASE_URL": _test_database_url("postgres", "test_gw0", host, port),
            "DATABASE_URL_DIRECT": _test_database_url(
                "suresight_migrator", "suresight_template", host, port
            ),
        }
    )
    return environment


def _request_json(url: str, token: str) -> object:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def artifact_duration(content: bytes) -> float | None:
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            metric_file = next(
                (name for name in archive.namelist() if name.endswith("tier1-gate.json")), None
            )
            if metric_file is None:
                return None
            metrics = json.loads(archive.read(metric_file))
    except (BadZipFile, json.JSONDecodeError):
        return None
    if not isinstance(metrics, dict):
        return None
    duration = cast(dict[str, object], metrics).get("duration_seconds")
    return float(duration) if isinstance(duration, (int, float)) else None


def _workflow_runs(
    api_url: str, repository: str, token: str, current_run: str | None
) -> list[dict[str, object]]:
    url = (
        f"{api_url.rstrip('/')}/repos/{repository}/actions/workflows/tier1-pr.yml/runs"
        "?per_page=100&status=completed"
    )
    try:
        body = _request_json(url, token)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as error:
        raise RuntimeError("Unable to read prior Tier 1 workflow durations") from error
    if not isinstance(body, dict):
        raise RuntimeError("GitHub returned an invalid Tier 1 workflow history")
    workflow_runs = cast(dict[str, object], body).get("workflow_runs")
    if not isinstance(workflow_runs, list):
        raise RuntimeError("GitHub returned an invalid Tier 1 workflow history")
    records: list[dict[str, object]] = []
    for item in cast(list[object], workflow_runs):
        if not isinstance(item, dict):
            continue
        record = cast(dict[str, object], item)
        if str(record.get("id")) != current_run:
            records.append(record)
    records.sort(key=_run_number, reverse=True)
    return records


def _pyright_command() -> list[str]:
    """Return repository-wide Pyright by default or validate explicit scoped targets."""
    command = ["uv", "run", "pyright"]
    raw_targets = os.environ.get("SURESIGHT_TIER1_PYRIGHT_FILES")
    if raw_targets is None:
        return command
    try:
        parsed = json.loads(raw_targets)
    except json.JSONDecodeError as error:
        raise RuntimeError("SURESIGHT_TIER1_PYRIGHT_FILES must be a JSON string array") from error
    if not isinstance(parsed, list):
        raise RuntimeError("SURESIGHT_TIER1_PYRIGHT_FILES must be a JSON string array")
    if not parsed:
        return []
    targets: list[str] = []
    for target in cast(list[object], parsed):
        if not isinstance(target, str) or not target.strip():
            raise RuntimeError("SURESIGHT_TIER1_PYRIGHT_FILES contains an invalid path")
        path = (ROOT / target).resolve()
        if not path.is_relative_to(ROOT) or not path.is_file() or path.suffix != ".py":
            raise RuntimeError(
                "SURESIGHT_TIER1_PYRIGHT_FILES must name Python files inside the repository"
            )
        targets.append(path.relative_to(ROOT).as_posix())
    return [*command, *targets]


def _run_number(record: dict[str, object]) -> int:
    number = record.get("run_number")
    return number if isinstance(number, int) else 0


def _run_artifact_duration(api_url: str, repository: str, token: str, run_id: int) -> float | None:
    artifacts_url = f"{api_url.rstrip('/')}/repos/{repository}/actions/runs/{run_id}/artifacts"
    artifact_body = _request_json(artifacts_url, token)
    if not isinstance(artifact_body, dict):
        raise RuntimeError("GitHub returned invalid Tier 1 artifact metadata")
    artifacts = cast(dict[str, object], artifact_body).get("artifacts")
    if not isinstance(artifacts, list):
        raise RuntimeError("GitHub returned invalid Tier 1 artifact metadata")
    artifact_records = [
        cast(dict[str, object], item)
        for item in cast(list[object], artifacts)
        if isinstance(item, dict)
    ]
    metric = next(
        (
            item
            for item in artifact_records
            if item.get("name") == f"tier1-duration-{run_id}" and item.get("expired") is False
        ),
        None,
    )
    if metric is None:
        return None
    download_url = metric.get("archive_download_url")
    if not isinstance(download_url, str):
        raise RuntimeError("GitHub Tier 1 artifact has no download URL")
    request = urllib.request.Request(download_url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return artifact_duration(response.read())


def previous_durations() -> list[float]:
    repository = os.environ.get("GITHUB_REPOSITORY")
    api_url = os.environ.get("GITHUB_API_URL")
    token = os.environ.get("GITHUB_TOKEN")
    if not repository or not api_url or not token:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            raise RuntimeError("GitHub workflow identity is required to read Tier 1 run history")
        return []
    current_run = os.environ.get("GITHUB_RUN_ID")
    durations: list[float] = []
    for run in _workflow_runs(api_url, repository, token, current_run):
        run_id = run.get("id")
        if not isinstance(run_id, int):
            continue
        try:
            duration = _run_artifact_duration(api_url, repository, token, run_id)
            if duration is not None:
                durations.append(duration)
        except urllib.error.HTTPError as error:
            if error.code not in {401, 403, 404}:
                raise RuntimeError("Unable to read prior Tier 1 duration artifact") from error
            print(
                f"Tier 1 duration artifact for run {run_id} is unavailable "
                f"(HTTP {error.code}); excluding it from history",
                file=sys.stderr,
            )
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as error:
            raise RuntimeError("Unable to read prior Tier 1 duration artifact") from error
        if len(durations) == 19:
            break
    return durations


def _checks() -> list[tuple[list[str], Path, dict[str, str] | None]]:
    base_environment: dict[str, str] | None = None
    checks = [
        (["uv", "run", "ruff", "check", "."], ROOT, base_environment),
        (["uv", "run", "ruff", "format", "--check", "."], ROOT, base_environment),
    ]
    pyright_command = _pyright_command()
    if pyright_command:
        checks.append((pyright_command, ROOT, base_environment))
    checks.extend(
        [
            (["uv", "run", "python", "scripts/check_sql_clock.py"], ROOT, base_environment),
            (
                [
                    "uv",
                    "run",
                    "pytest",
                    "-q",
                    "tests/test_mcp_tool_contract.py",
                    "tests/test_mcp_tool_eval_matrix.py",
                ],
                ROOT,
                base_environment,
            ),
            (["npm", "run", "lint"], WEB, base_environment),
            (["npm", "run", "typecheck"], WEB, base_environment),
            (["npm", "test"], WEB, base_environment),
            (
                [
                    "uv",
                    "run",
                    "pytest",
                    "-q",
                    "-n",
                    "auto",
                    "--suresight-test-harness",
                    "-m",
                    "not langsmith",
                ],
                ROOT,
                _test_environment(),
            ),
        ]
    )
    return checks


def _write_metrics(path: Path, *, duration: float, history: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "gate": "tier1-pr",
                "duration_seconds": round(duration, 3),
                "previous_durations_seconds": [round(item, 3) for item in history],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def check_budget(duration: float, history: list[float]) -> None:
    samples = [*history[:19], duration]
    if len(samples) < 20:
        ceiling = 360.0
        measure = duration
        label = "first-20-run fixed ceiling"
    else:
        sorted_samples = sorted(samples[-20:])
        measure = sorted_samples[math.ceil(0.95 * len(sorted_samples)) - 1]
        ceiling = 300.0
        label = "last-20-run p95"
    print(f"Tier 1 {label}: {measure:.3f}s / {ceiling:.0f}s")
    exceeded = measure > ceiling if len(samples) < 20 else measure >= ceiling
    if exceeded:
        raise RuntimeError(f"Tier 1 duration budget exceeded ({label})")


def main() -> int:
    metrics_path_value = os.environ.get("SURESIGHT_CI_METRICS_PATH")
    if not metrics_path_value:
        raise RuntimeError("SURESIGHT_CI_METRICS_PATH must point to the workflow metrics artifact")
    metrics_path = Path(metrics_path_value)
    history = previous_durations()
    started = time.monotonic()
    failed = False
    try:
        for command, cwd, environment in _checks():
            print(f"$ {' '.join(command)}", flush=True)
            completed = subprocess.run(command, cwd=cwd, env=environment, check=False)
            if completed.returncode != 0:
                failed = True
                break
    finally:
        duration = time.monotonic() - started
        _write_metrics(metrics_path, duration=duration, history=history)
    try:
        check_budget(duration, history)
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
