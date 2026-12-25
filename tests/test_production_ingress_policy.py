"""Policy checks for the production Docker Compose and Caddy ingress."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml

ROOT = Path(__file__).parents[1]
COMPOSE_PATH = ROOT / "docker-compose.prod.yml"
CADDYFILE_PATH = ROOT / "Caddyfile"


def _load_compose() -> dict[str, Any]:
    with COMPOSE_PATH.open(encoding="utf-8") as compose_file:
        return cast(dict[str, Any], yaml.safe_load(compose_file))


def test_production_services_are_private_except_caddy_and_have_health_checks() -> None:
    compose = _load_compose()
    services = compose["services"]
    assert set(services) == {"db-bootstrap", "migrate", "api", "mcp", "agent", "worker", "caddy"}
    assert "postgres" not in services
    assert "mock-ring" not in services

    for name in ("api", "mcp", "agent", "worker"):
        assert services[name]["restart"] == "unless-stopped"
        healthcheck = services[name]["healthcheck"]["test"]
        assert "/' + path" in healthcheck[-1]
        assert "healthz" in healthcheck[-1]
        assert "readyz" in healthcheck[-1]

    for name in ("mcp", "agent", "worker"):
        assert "ports" not in services[name]
    assert services["api"]["networks"] == ["edge", "backend"]
    assert services["mcp"]["networks"] == ["backend"]
    assert services["agent"]["networks"] == ["backend"]
    assert services["worker"]["networks"] == ["backend"]

    memory_limits = {name: services[name]["mem_limit"] for name in services}
    assert memory_limits == {
        "db-bootstrap": "64m",
        "migrate": "256m",
        "api": "448m",
        "mcp": "256m",
        "agent": "320m",
        "worker": "192m",
        "caddy": "96m",
    }
    memory_mib = sum(int(limit.removesuffix("m")) for limit in memory_limits.values())
    assert memory_mib <= 1700

    for name in ("migrate", "api", "mcp", "agent", "worker"):
        assert services[name]["image"].startswith("ghcr.io/sawyer0/suresight-backend:")
        assert "build" not in services[name]

    caddy_ports = services["caddy"]["ports"]
    assert {(port["published"], port["protocol"]) for port in caddy_ports} == {
        ("80", "tcp"),
        ("443", "tcp"),
    }


def test_migration_is_one_off_and_caddy_forwards_required_callbacks_to_api() -> None:
    compose = _load_compose()
    bootstrap = compose["services"]["db-bootstrap"]
    assert bootstrap["profiles"] == ["ops"]
    assert bootstrap["restart"] == "no"
    assert bootstrap["command"] == ["uv", "run", "python", "scripts/bootstrap_prod_database.py"]
    migration = compose["services"]["migrate"]
    assert migration["profiles"] == ["ops"]
    assert migration["restart"] == "no"
    assert migration["command"] == ["uv", "run", "alembic", "upgrade", "head"]
    assert "depends_on" not in compose["services"]["api"]

    caddyfile = CADDYFILE_PATH.read_text(encoding="utf-8")
    assert "{$SURESIGHT_API_HOST}" in caddyfile
    assert compose["services"]["caddy"]["environment"]["SURESIGHT_API_HOST"] == (
        "api.suresight.app"
    )
    assert "path /ring/token-exchange /webhooks/ring" in caddyfile
    assert caddyfile.count("reverse_proxy api:8080") == 2
    assert "reverse_proxy mcp:" not in caddyfile
    assert "reverse_proxy agent:" not in caddyfile


def test_callback_authentication_remains_in_the_api() -> None:
    source_root = ROOT / "services" / "api" / "routes"
    assert "verify_ring_signature" in (source_root / "ring_webhooks.py").read_text()
    assert "_verify_request" in (source_root / "alexa.py").read_text()
    assert "verify_bridge_authentication" in (source_root / "alexa_smart_home.py").read_text()


def test_api_uses_one_uvicorn_worker() -> None:
    source = (ROOT / "services" / "api" / "__main__.py").read_text(encoding="utf-8")
    assert "workers=1" in source


def test_bedrock_bearer_token_is_forwarded_only_to_bedrock_services() -> None:
    services = _load_compose()["services"]
    for name in ("mcp", "agent", "worker"):
        assert "AWS_BEARER_TOKEN_BEDROCK" in services[name]["environment"]
    assert "AWS_BEARER_TOKEN_BEDROCK" not in services["api"]["environment"]


def test_backend_image_is_published_to_ghcr_from_main_by_commit_sha() -> None:
    workflow = (ROOT / ".github" / "workflows" / "backend-image.yml").read_text(encoding="utf-8")
    assert "branches: [main]" in workflow
    assert "packages: write" in workflow
    assert "type=sha,format=long,prefix=sha-" in workflow
    assert "platforms: linux/amd64" in workflow
    assert "push: true" in workflow
