"""Shared billing-related application settings validation."""

from __future__ import annotations


def validate_billing_staging_override(*, app_env: str, enabled: bool, app_env_is_set: bool) -> None:
    """Require an explicitly configured non-production environment for bypass."""
    if not enabled:
        return
    if not app_env_is_set:
        raise ValueError("APP_ENV must be configured when the billing override is enabled")
    if app_env == "production":
        raise ValueError("SURESIGHT_BILLING_STAGING_OVERRIDE is forbidden in production")
