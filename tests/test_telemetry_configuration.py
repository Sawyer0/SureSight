"""OpenSpec queryable-observability startup configuration contract tests."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from pydantic import SecretStr, ValidationError
from services.agent.settings import Settings as AgentSettings
from services.api.settings import Settings as ApiSettings
from services.mcp.settings import Settings as McpSettings
from services.worker.settings import Settings as WorkerSettings


@pytest.mark.parametrize(
    "settings_type,values",
    [
        (
            ApiSettings,
            {"database_url": "postgresql://localhost/test", "app_alembic_head": "test"},
        ),
        (
            McpSettings,
            {
                "database_url": "postgresql://localhost/test",
                "write_database_url": "postgresql://localhost/test",
                "app_alembic_head": "test",
                "app_origin": "https://example.test",
                "session_signing_key": SecretStr("t" * 32),
                "invitation_token_encryption_keys": {1: SecretStr("test")},
                "invitation_current_key_version": 1,
            },
        ),
        (
            AgentSettings,
            {
                "database_url": "postgresql://localhost/test",
                "database_url_direct": "postgresql://localhost/test",
                "internal_token": SecretStr("t" * 32),
                "mcp_url": "http://mcp.test",
                "SURESIGHT_MCP_SESSION_SIGNING_KEY": SecretStr("t" * 32),
            },
        ),
        (
            WorkerSettings,
            {
                "database_url": "postgresql://localhost/test",
                "app_alembic_head": "test",
                "weather_user_agent": "test-agent",
                "agent_internal_url": "http://agent.test",
                "agent_internal_token": SecretStr("t" * 32),
            },
        ),
    ],
)
@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_deployed_services_reject_missing_otlp_destination(
    settings_type: Callable[..., object], values: dict[str, object], app_env: str
) -> None:
    with pytest.raises(ValidationError, match="SURESIGHT_OTLP_ENDPOINT"):
        settings_type(**values, APP_ENV=app_env, SURESIGHT_OTLP_ENDPOINT=None)
