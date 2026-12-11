"""Compare private staging MCP tool lists with the checked-in role contract."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

CONTRACT_PATH = Path(__file__).parents[1] / "evals" / "suresight-mcp-tools.json"
PROFILES = (
    "holder|false",
    "holder|true",
    "manager|false",
    "manager|true",
    "person_at_home|false",
    "person_at_home|true",
    "circle_member|false",
    "circle_member|true",
    "system_agent|false",
    "system_agent|true",
)


def _tools(output: str) -> list[dict[str, Any]]:
    envelope = cast(dict[str, Any], json.loads(output))
    result = cast(dict[str, Any], envelope["result"])
    return cast(list[dict[str, Any]], result["tools"])


def main() -> None:
    server_url = os.environ.get("SURESIGHT_STAGING_MCP_URL")
    inspector_version = os.environ.get("MCP_INSPECTOR_VERSION")
    serialized_tokens = os.environ.get("SURESIGHT_STAGING_PROFILE_TOKENS")
    if not server_url or not inspector_version or not serialized_tokens:
        raise SystemExit(
            "SURESIGHT_STAGING_MCP_URL, MCP_INSPECTOR_VERSION, and "
            "SURESIGHT_STAGING_PROFILE_TOKENS are required"
        )

    expected_contract = cast(dict[str, Any], json.loads(CONTRACT_PATH.read_text(encoding="utf-8")))
    expected_profiles = cast(dict[str, dict[str, Any]], expected_contract["profiles"])
    tokens = cast(dict[str, str], json.loads(serialized_tokens))
    missing = set(PROFILES) - tokens.keys()
    if missing:
        raise SystemExit(f"Missing staging bearer token profiles: {', '.join(sorted(missing))}")

    for profile in PROFILES:
        command = [
            "npx",
            "--yes",
            f"@modelcontextprotocol/inspector@{inspector_version}",
            "--cli",
            "--transport",
            "http",
            "--server-url",
            server_url,
            "--header",
            f"Authorization: Bearer {tokens[profile]}",
            "--method",
            "tools/list",
            "--strict",
            "--format",
            "json",
        ]
        completed = subprocess.run(command, check=False, capture_output=True, text=True)
        if completed.returncode != 0:
            raise SystemExit(f"Inspector failed for {profile} with exit {completed.returncode}")
        actual_tools = _tools(completed.stdout)
        expected_tools = expected_profiles[profile]["tools"]
        if actual_tools != expected_tools:
            actual_names = [tool.get("name") for tool in actual_tools]
            expected_names = [tool.get("name") for tool in expected_tools]
            raise SystemExit(
                f"Staging tool contract mismatch for {profile}: "
                f"expected {expected_names}, received {actual_names}"
            )
        print(f"{profile}: contract matches ({len(actual_tools)} tools)")


if __name__ == "__main__":
    main()
