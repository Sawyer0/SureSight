"""Stage 4 §2.3 Inspector contract checks against the nightly profile runner."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from scripts import check_staging_inspector


def _contract() -> dict[str, Any]:
    path = Path(__file__).parents[1] / "evals" / "suresight-mcp-tools.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def test_inspector_checks_each_contract_profile_with_strict_schema_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = _contract()
    monkeypatch.setenv("SURESIGHT_STAGING_MCP_URL", "https://staging.invalid/mcp")
    monkeypatch.setenv("MCP_INSPECTOR_VERSION", "2.18.0")
    tokens = {profile: f"token-{index}" for index, profile in enumerate(contract["profiles"])}
    monkeypatch.setenv("SURESIGHT_STAGING_PROFILE_TOKENS", json.dumps(tokens))
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        profile = next(
            argument for argument in command if argument.startswith("Authorization: Bearer token-")
        )
        index = int(profile.removeprefix("Authorization: Bearer token-"))
        contract_profile = list(cast(dict[str, Any], contract["profiles"]).values())[index]
        stdout = json.dumps({"result": {"tools": contract_profile["tools"]}})
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(check_staging_inspector.subprocess, "run", run)
    check_staging_inspector.main()

    assert len(commands) == len(contract["profiles"])
    assert all(command[command.index("--strict")] == "--strict" for command in commands)
    assert all(command[-2:] == ["--format", "json"] for command in commands)


def test_inspector_requires_tokens_for_every_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SURESIGHT_STAGING_MCP_URL", "https://staging.invalid/mcp")
    monkeypatch.setenv("MCP_INSPECTOR_VERSION", "2.18.0")
    monkeypatch.setenv("SURESIGHT_STAGING_PROFILE_TOKENS", "{}")

    with pytest.raises(SystemExit, match="Missing staging bearer token profiles"):
        check_staging_inspector.main()
