"""Build token keyrings from configured base64 key material."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping

from suresight_core.ring.crypto import TokenKeyring


def keyring_from_base64(current_version: int, encoded_keys: Mapping[int, str]) -> TokenKeyring:
    """Decode validated base64 key settings and construct an immutable keyring."""
    keys: dict[int, bytes] = {}
    for version, encoded in encoded_keys.items():
        try:
            keys[version] = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError(
                f"The configured token encryption key version {version} is not valid base64"
            ) from error
    return TokenKeyring(current_version=current_version, keys=keys)
