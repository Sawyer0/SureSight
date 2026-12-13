"""Shared validation and rate-limit operations for browser authentication."""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime
from typing import Protocol
from uuid import UUID

from fastapi import HTTPException, Request
from psycopg import Connection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from suresight_core.channels.delivery_types import ProviderReceipt

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_PATTERN = re.compile(r"^\+[1-9][0-9]{7,14}$")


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


class SmsChallengeSender(Protocol):
    """Configured SMS operation for phone verification."""

    def send_challenge_code(self, phone_e164: str, code: str) -> object:
        """Send a six-digit challenge code to the requested E.164 phone."""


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


class PhoneChallengeRequest(BaseModel):
    """Phone number to verify for later SMS delivery."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    phone_e164: str

    @field_validator("phone_e164")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        if not _PHONE_PATTERN.fullmatch(value):
            raise ValueError("Phone number must be in E.164 format")
        return value


class PhoneChallengeVerification(BaseModel):
    """Six-digit code for the user's current pending phone challenge."""

    model_config = ConfigDict(extra="forbid", frozen=True)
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
