"""Runtime-derived, purpose-separated cryptographic material for tests."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass, field

from pydantic import SecretStr


@dataclass(frozen=True, repr=False)
class SureSightTestKeys:
    """Derive unrelated test keys from one ephemeral pytest-session seed."""

    _seed: bytes = field(repr=False)

    def __repr__(self) -> str:
        return "SureSightTestKeys(<runtime-derived>)"

    def raw(self, purpose: str) -> bytes:
        """Return a 32-byte key derived for one named test purpose."""
        if not purpose.strip():
            raise ValueError("A non-empty test-key purpose is required")
        return hmac.digest(self._seed, b"suresight-pytest-v1\0" + purpose.encode(), hashlib.sha256)

    def text(self, purpose: str) -> str:
        """Return a printable 64-character hex form for settings inputs."""
        return self.raw(purpose).hex()

    def secret(self, purpose: str) -> SecretStr:
        """Return the printable form wrapped as a secret setting."""
        return SecretStr(self.text(purpose))

    def base64(self, purpose: str) -> str:
        """Return a base64 form for settings that decode key material."""
        return base64.b64encode(self.raw(purpose)).decode("ascii")

    def keyring_json(self, purpose: str, version: int = 1) -> str:
        """Return a JSON keyring value compatible with SureSight settings."""
        if version < 1:
            raise ValueError("A positive test-key version is required")
        return json.dumps({str(version): self.base64(purpose)}, separators=(",", ":"))
