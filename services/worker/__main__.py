"""Run the worker's private HTTP health listener."""

import uvicorn
from services.worker.main import create_app
from services.worker.settings import Settings

from suresight_core.ring.settings import RingSettings


def main() -> None:
    """Start the worker health listener on its private port."""
    settings = Settings.load()
    ring_settings = RingSettings.load()
    uvicorn.run(
        create_app(settings, ring_settings=ring_settings),
        host=settings.health_host,
        port=settings.health_port,
    )


if __name__ == "__main__":
    main()
