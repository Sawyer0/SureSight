"""Copy self-contained Pip mascot and neutral icon assets into apps/web/landing/assets/."""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PUBLIC = ROOT / "apps" / "web" / "public"
TARGET_ASSETS = ROOT / "apps" / "web" / "landing" / "assets"

MASCOT_POSES = (
    "pip-clear.png",
    "pip-inspect.png",
    "pip-lantern.png",
    "pip-lost.png",
    "pip-package.png",
    "pip-wave.png",
)
MASCOT_SEASONS = ("neutral", "holiday")
ICON_FILES = (
    "apple-touch-icon.png",
    "favicon-32.png",
    "favicon-64.png",
    "favicon-192.png",
    "icon-192.png",
    "icon-512.png",
)


def copy_required_file(source: Path, destination: Path) -> None:
    """Copy one required asset, failing loudly if the source file is missing."""
    if not source.is_file():
        raise FileNotFoundError(f"Required landing asset not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def sync_landing_assets() -> int:
    """Sync mascot PNGs and neutral icons into apps/web/landing/assets/."""
    copied = 0
    copy_required_file(
        SOURCE_PUBLIC / "mascot" / "pip-base.png",
        TARGET_ASSETS / "mascot" / "pip-base.png",
    )
    copied += 1
    for season in MASCOT_SEASONS:
        for filename in MASCOT_POSES:
            copy_required_file(
                SOURCE_PUBLIC / "mascot" / season / filename,
                TARGET_ASSETS / "mascot" / season / filename,
            )
            copied += 1
    for filename in ICON_FILES:
        copy_required_file(
            SOURCE_PUBLIC / "icons" / filename,
            TARGET_ASSETS / "icons" / filename,
        )
        copied += 1
    copy_required_file(
        SOURCE_PUBLIC / "favicon.ico",
        TARGET_ASSETS.parent / "favicon.ico",
    )
    copied += 1
    return copied


if __name__ == "__main__":
    total = sync_landing_assets()
    print(f"Synced {total} landing assets to {TARGET_ASSETS}")
