"""Local live-view signing key setup script behavior."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from support_keys import SureSightTestKeys

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ensure_live_view_signing_key.py"
_KEY_LINE = re.compile(r"^SURESIGHT_LIVE_VIEW_SIGNING_KEY=([0-9a-f]{64})$", re.MULTILINE)


def test_script_creates_private_env_from_template_and_generates_key(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    result = subprocess.run(
        [sys.executable, str(_SCRIPT), "--env-file", str(env_file)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "configured" in result.stdout
    assert _KEY_LINE.search(env_file.read_text(encoding="utf-8"))
    assert "SURESIGHT_LIVE_VIEW_SIGNING_KEY=" not in result.stdout
    assert env_file.stat().st_mode & 0o077 == 0


def test_script_preserves_an_existing_signing_key(
    tmp_path: Path, suresight_test_keys: SureSightTestKeys
) -> None:
    env_file = tmp_path / ".env"
    original_key = suresight_test_keys.text("live-view-env-preserve")
    env_file.write_text(f"OTHER_SETTING=value\nSURESIGHT_LIVE_VIEW_SIGNING_KEY={original_key}\n")

    result = subprocess.run(
        [sys.executable, str(_SCRIPT), "--env-file", str(env_file)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert result.stdout.strip().endswith("already configured in " + str(env_file))
    assert env_file.read_text(encoding="utf-8") == (
        f"OTHER_SETTING=value\nSURESIGHT_LIVE_VIEW_SIGNING_KEY={original_key}\n"
    )
    assert original_key not in result.stdout
