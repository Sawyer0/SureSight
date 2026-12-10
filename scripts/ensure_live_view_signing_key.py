#!/usr/bin/env python3
"""Create a local live-view signing key in the repository environment file."""

from __future__ import annotations

import argparse
import os
import secrets
import stat
import sys
import tempfile
from pathlib import Path

_KEY_NAME = "SURESIGHT_LIVE_VIEW_SIGNING_KEY"
_PLACEHOLDERS = {
    "",
    "replace-with-a-distinct-32-byte-local-key",
    "replace-with-32-byte-local-key",
}
_ROOT = Path(__file__).resolve().parents[1]


def ensure_signing_key(env_path: Path, template_path: Path) -> str:
    """Install a fresh key if missing, leaving configured keys untouched."""
    created_from_template = not env_path.exists()
    if created_from_template:
        if not template_path.is_file():
            raise FileNotFoundError(f"Environment template not found: {template_path}")
        contents = template_path.read_text(encoding="utf-8")
    else:
        contents = env_path.read_text(encoding="utf-8")

    lines = contents.splitlines(keepends=True)
    matches = [index for index, line in enumerate(lines) if _is_key_assignment(line)]
    if len(matches) > 1:
        raise ValueError(f"{_KEY_NAME} appears more than once in {env_path}")
    if matches:
        index = matches[0]
        existing_value = _assignment_value(lines[index])
        if existing_value not in _PLACEHOLDERS:
            if len(existing_value.encode("utf-8")) < 32:
                raise ValueError(f"Existing {_KEY_NAME} must be at least 32 bytes")
            return "already configured"
        newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
        lines[index] = f"{_KEY_NAME}={secrets.token_hex(32)}{newline}"
    else:
        if contents and not contents.endswith(("\n", "\r")):
            lines.append("\n")
        lines.append(f"{_KEY_NAME}={secrets.token_hex(32)}\n")

    _write_private_file(env_path, "".join(lines))
    return "created from template and configured" if created_from_template else "configured"


def _is_key_assignment(line: str) -> bool:
    """Return whether a dotenv line assigns the live-view signing key."""
    stripped = line.lstrip()
    return stripped.startswith(f"{_KEY_NAME}=")


def _assignment_value(line: str) -> str:
    """Read an unquoted or simply quoted dotenv assignment value."""
    value = line.split("=", maxsplit=1)[1].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _write_private_file(path: Path, contents: str) -> None:
    """Atomically write environment contents with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as temporary_file:
            temporary_file.write(contents)
        temporary_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def main() -> int:
    """Populate the signing key without printing its value."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--env-file",
        type=Path,
        default=_ROOT / ".env",
        help="environment file to update (default: repository .env)",
    )
    args = parser.parse_args()
    try:
        result = ensure_signing_key(args.env_file, _ROOT / ".env.example")
    except (OSError, ValueError) as error:
        print(f"Unable to configure {_KEY_NAME}: {error}", file=sys.stderr)
        return 1
    print(f"{_KEY_NAME}: {result} in {args.env_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
