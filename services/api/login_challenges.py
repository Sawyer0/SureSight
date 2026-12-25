"""Shared validation and rate-limit operations for browser authentication."""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from psycopg import Connection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from suresight_core.channels.delivery_types import ProviderReceipt

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class EmailCodeSender(Protocol):
    """Configured provider-neutral email operation for a login code."""

    def send_code(
        self, email: str, code: str, connection: Connection[tuple[object, ...]]
    ) -> object:
        """Send a locally rendered, short-lived sign-in code."""


class AccountDeletionEmailSender(Protocol):
    """Provider operation for a post-deletion confirmation message."""

    def send_account_deletion_confirmation(
        self, email: str, connection: Connection[tuple[object, ...]]
    ) -> ProviderReceipt:
        """Send a deletion receipt to the verified address after the purge."""
        ...


class LoginRequest(BaseModel):
    """Normalized email submitted to request a one-time code."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not _EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized


class LoginVerification(LoginRequest):
    """One-time code submitted to create a browser session."""

    code: str = Field(pattern=r"^[0-9]{6}$")


def source_ip(request: Request) -> str:
    """Read the direct peer address without trusting forwarded headers."""
    if request.client is None or not request.client.host:
        raise HTTPException(status_code=400, detail="Source IP is unavailable")
    return request.client.host


def private_digest(key: bytes, value: str) -> bytes:
    """Key hashes for low-entropy identifiers stored in rate-limit tables."""
    return hmac.digest(key, value.encode("utf-8"), hashlib.sha256)


def code_digest(key: bytes, code_id: UUID, code: str) -> bytes:
    """Hash an OTP with a secret pepper and its unique challenge identifier."""
    return hmac.digest(key, code_id.bytes + code.encode("ascii"), hashlib.sha256)


def reserve_rate_limit(
    conn: Connection[tuple[object, ...]],
    scope: str,
    digest: bytes,
    now: datetime,
    cap: int,
) -> bool:
    """Atomically reserve a request within the current UTC hour."""
    window_start = now.replace(minute=0, second=0, microsecond=0)
    row = conn.execute(
        """INSERT INTO app.auth_rate_limits (scope, subject_hash, window_started_at, request_count)
           VALUES (%s, %s, %s, 1)
           ON CONFLICT (scope, subject_hash, window_started_at)
           DO UPDATE SET request_count = app.auth_rate_limits.request_count + 1
           WHERE app.auth_rate_limits.request_count < %s RETURNING request_count""",
        (scope, digest, window_start, cap),
    ).fetchone()
    return row is not None


def prune_rate_limits(conn: Connection[tuple[object, ...]], now: datetime) -> None:
    """Remove expired hourly counters through the indexed window boundary."""
    cutoff = now.replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
    conn.execute("DELETE FROM app.auth_rate_limits WHERE window_started_at < %s", (cutoff,))


def upsert_user_by_email(conn: Connection[tuple[object, ...]], email: str) -> UUID:
    """Find or create the normalized email account shared by sign-in flows."""
    row = conn.execute(
        """INSERT INTO app.users (id, email, auth_subject)
           VALUES (%s, %s, %s)
           ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
           RETURNING id""",
        (uuid4(), email, f"email:{email}"),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise RuntimeError("Postgres did not return an email-authenticated user")
    return row[0]
