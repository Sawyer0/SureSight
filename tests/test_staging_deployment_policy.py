"""Checks the staging network boundary and release promotion gates."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import yaml
from scripts.deploy_release_via_ssm import build_remote_command

ROOT = Path(__file__).resolve().parents[1]


def read_workflow(name: str) -> dict[str, Any]:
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
    assert "NEXT_PUBLIC_SURESIGHT_API_URL: https://api.staging.suresight.app" in staging_text
    assert "NEXT_PUBLIC_SURESIGHT_API_URL: https://api.suresight.app" in production_text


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


def test_release_deploys_use_environment_scoped_bundles_and_bounded_ssm_waits() -> None:
    staging = (ROOT / ".github" / "workflows" / "staging-deploy.yml").read_text(
        encoding="utf-8"
    )
    production = (ROOT / ".github" / "workflows" / "promote-production.yml").read_text(
        encoding="utf-8"
    )
    infrastructure = (ROOT / "infra" / "staging-environment.yml").read_text(
        encoding="utf-8"
    )

    assert "releases/staging/${RELEASE_SHA}.tar.gz" in staging
    assert "releases/production/${RELEASE_SHA}.tar.gz" in production
    assert "releases/staging/*" in infrastructure
    assert "releases/production/*" in infrastructure
    assert "aws ssm wait command-executed" not in staging + production
    assert staging.count("scripts/deploy_release_via_ssm.py") == 1
    assert production.count("scripts/deploy_release_via_ssm.py") == 1
    assert "--environment=preview" in staging
    assert "--build-env" not in staging + production
    assert "NEXT_PUBLIC_SURESIGHT_API_URL: https://api.staging.suresight.app" in staging
    assert "NEXT_PUBLIC_SURESIGHT_API_URL: https://api.suresight.app" in production


def test_inspector_reusable_workflow_receives_only_profile_tokens() -> None:
    staging = read_workflow("staging-deploy.yml")
    inspector = read_workflow("mcp-staging-inspector.yml")

    assert set(inspector["on"]["workflow_call"]["secrets"]) == {
        "SURESIGHT_STAGING_PROFILE_TOKENS"
    }
    assert set(staging["jobs"]["inspect-mcp"]["secrets"]) == {
        "SURESIGHT_STAGING_PROFILE_TOKENS"
    }


def test_production_tag_is_recorded_only_after_backend_deploy() -> None:
    production = read_workflow("promote-production.yml")
    steps = production["jobs"]["promote"]["steps"]
    names = [step.get("name", "") for step in steps]

    deploy_index = names.index("Deploy the approved backend image through Systems Manager")
    record_index = names.index("Record the successfully deployed production image tag")
    assert deploy_index < record_index


def test_ssm_release_command_uses_environment_scoped_bundle_and_runtime() -> None:
    staging_command = build_remote_command(
        "staging", "us-east-1", "release-bucket", "a" * 40, "project-id", "identity-id"
    )
    production_command = build_remote_command(
        "production", "us-east-1", "release-bucket", "b" * 40, None, None
    )

    assert "s3://release-bucket/releases/staging/" + "a" * 40 + ".tar.gz" in staging_command
    assert "s3://release-bucket/releases/production/" + "b" * 40 + ".tar.gz" in production_command
    assert "INFISICAL_PROJECT_ID=project-id" in staging_command
    assert "deploy_staging_runtime.sh" in staging_command
    assert "deploy_production_runtime.sh" in production_command
