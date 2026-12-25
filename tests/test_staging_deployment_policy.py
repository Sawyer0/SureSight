"""Checks the staging network boundary and release promotion gates."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def read_workflow(name: str) -> dict[str, object]:
    # BaseLoader keeps GitHub's YAML 1.2 `on` key as a string.
    parsed = yaml.load(
        (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert isinstance(parsed, dict)
    return parsed


def test_staging_mcp_is_only_published_on_the_private_inspector_port() -> None:
    production = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    staging = yaml.safe_load((ROOT / "docker-compose.staging.yml").read_text(encoding="utf-8"))

    assert "ports" not in production["services"]["mcp"]
    assert staging["services"]["mcp"]["ports"] == ["8081:8080"]
    assert staging["services"]["caddy"]["environment"]["SURESIGHT_API_HOST"] == (
        "api.staging.suresight.app"
    )
    assert staging["services"]["api"]["environment"]["SURESIGHT_API_APP_ORIGIN"] == (
        "https://staging.suresight.app"
    )
    ingress = (ROOT / "infra" / "staging-environment.yml").read_text(encoding="utf-8")
    assert "FromPort: 8081\n          ToPort: 8081\n          SourceSecurityGroupId:" in ingress
    assert "FromPort: 22" not in ingress


def test_staging_verification_and_production_promotion_are_gated() -> None:
    staging = read_workflow("staging-deploy.yml")
    inspector = read_workflow("mcp-staging-inspector.yml")
    production = read_workflow("promote-production.yml")

    assert "workflow_run" in staging["on"]
    assert "workflow_call" in inspector["on"]
    jobs = staging["jobs"]
    assert jobs["inspect-mcp"]["needs"] == ["deploy-backend", "deploy-web"]
    assert jobs["request-live-sign-in-code"]["needs"] == [
        "deploy-backend",
        "deploy-web",
        "inspect-mcp",
    ]
    assert jobs["verify-live-sign-in"]["needs"] == "request-live-sign-in-code"
    assert jobs["verify-live-sign-in"]["environment"]["name"] == ("staging-email-verification")
    assert "workflow_dispatch" in production["on"]
    assert production["jobs"]["promote"]["environment"]["name"] == "production"
    staging_text = (ROOT / ".github" / "workflows" / "staging-deploy.yml").read_text(
        encoding="utf-8"
    )
    production_text = (ROOT / ".github" / "workflows" / "promote-production.yml").read_text(
        encoding="utf-8"
    )
    assert "NEXT_PUBLIC_SURESIGHT_API_URL=https://api.staging.suresight.app" in staging_text
    assert "NEXT_PUBLIC_SURESIGHT_API_URL=https://api.suresight.app" in production_text


def test_production_vercel_git_builds_are_skipped_but_previews_continue() -> None:
    script = ROOT / "apps" / "web" / "skip-production-git-build.sh"
    assert (ROOT / "apps" / "web" / "vercel.json").is_file()
    production = subprocess.run(
        ["bash", str(script)],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "VERCEL_ENV": "production"},
    )
    preview = subprocess.run(
        ["bash", str(script)],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "VERCEL_ENV": "preview"},
    )
    assert production.returncode == 0
    assert "promotion workflow" in production.stdout
    assert preview.returncode == 1
