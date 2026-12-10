"""Versioned AES-256-GCM encryption for Ring OAuth tokens."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from suresight_core.domain.errors import SureSightError

TokenKind = Literal["access", "refresh"]
_NONCE_SIZE = 12
_TAG_SIZE = 16
_KEY_SIZE = 32


class TokenEncryptionError(SureSightError):
    """Raised when a token envelope cannot be decrypted or authenticated."""

    def __init__(self, message: str) -> None:
        super().__init__("TOKEN_ENCRYPTION_FAILED", message)


@dataclass(frozen=True, slots=True)
class TokenKeyring:
    """Hold the active AES key and older versions needed to decrypt stored tokens."""

    current_version: int
    keys: Mapping[int, bytes] = field(repr=False)

    def __post_init__(self) -> None:
        """Validate and freeze the versioned key material."""
        frozen_keys = dict(self.keys)
        if self.current_version not in frozen_keys:
            raise ValueError("The current token encryption key version is unavailable")
        if any(version < 1 or version > 32767 for version in frozen_keys):
            raise ValueError("Token encryption key versions must fit PostgreSQL SMALLINT")
        if any(len(key) != _KEY_SIZE for key in frozen_keys.values()):
            raise ValueError("AES-256-GCM keys must contain exactly 32 bytes")
        object.__setattr__(self, "keys", MappingProxyType(frozen_keys))


def encrypt_token(
    keyring: TokenKeyring,
    link_id: UUID,
    token_kind: TokenKind,
    token: str,
) -> tuple[int, bytes]:
    """Encrypt a token with the current key and bind it to its Ring link and kind."""
    if not token:
        raise ValueError("A non-empty Ring token is required for encryption")
    key = keyring.keys[keyring.current_version]
    nonce = os.urandom(_NONCE_SIZE)
    ciphertext = AESGCM(key).encrypt(
        nonce, token.encode("utf-8"), _associated_data(link_id, token_kind, keyring.current_version)
    )
    return keyring.current_version, nonce + ciphertext


def decrypt_token(
    keyring: TokenKeyring,
    link_id: UUID,
    token_kind: TokenKind,
    key_version: int,
    envelope: bytes,
) -> str:
    """Authenticate and decrypt a token envelope using its stored key version."""
    key = keyring.keys.get(key_version)
    if key is None:
        raise TokenEncryptionError("The stored Ring token key version is unavailable")
    if len(envelope) < _NONCE_SIZE + _TAG_SIZE:
        raise TokenEncryptionError("The stored Ring token envelope is truncated")

    nonce = envelope[:_NONCE_SIZE]
    ciphertext = envelope[_NONCE_SIZE:]
    try:
        plaintext = AESGCM(key).decrypt(
            nonce,
            ciphertext,
            _associated_data(link_id, token_kind, key_version),
        )
    except InvalidTag as error:
        raise TokenEncryptionError("The stored Ring token failed authentication") from error
    return plaintext.decode("utf-8")


def encrypt_invitation_token(
    keyring: TokenKeyring,
    invitation_id: UUID,
    token: str,
) -> tuple[int, bytes]:
    """Encrypt a delivery token and bind it to its invitation record."""
    if not token:
        raise ValueError("A non-empty invitation token is required for encryption")
    key_version = keyring.current_version
    nonce = os.urandom(_NONCE_SIZE)
    ciphertext = AESGCM(keyring.keys[key_version]).encrypt(
        nonce,
        token.encode("utf-8"),
        _invitation_associated_data(invitation_id, key_version),
    )
    return key_version, nonce + ciphertext


def decrypt_invitation_token(
    keyring: TokenKeyring,
    invitation_id: UUID,
    key_version: int,
    envelope: bytes,
) -> str:
    """Decrypt a delivery token only for its invitation and key version."""
    key = keyring.keys.get(key_version)
    if key is None:
        raise TokenEncryptionError("The stored invitation token key version is unavailable")
    if len(envelope) < _NONCE_SIZE + _TAG_SIZE:
        raise TokenEncryptionError("The stored invitation token envelope is truncated")
    nonce = envelope[:_NONCE_SIZE]
    ciphertext = envelope[_NONCE_SIZE:]
    try:
        plaintext = AESGCM(key).decrypt(
            nonce,
            ciphertext,
            _invitation_associated_data(invitation_id, key_version),
        )
    except InvalidTag as error:
        raise TokenEncryptionError("The stored invitation token failed authentication") from error
    return plaintext.decode("utf-8")


def _associated_data(link_id: UUID, token_kind: TokenKind, key_version: int) -> bytes:
    """Bind ciphertext to its link, token type, and key version."""
    return f"suresight:ring:{link_id}:{token_kind}:{key_version}".encode("ascii")


def _invitation_associated_data(invitation_id: UUID, key_version: int) -> bytes:
    """Bind ciphertext to its invitation record and key version."""
    return f"suresight:invitation:{invitation_id}:{key_version}".encode("ascii")
