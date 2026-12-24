"""Run the ingress API health listener."""

import uvicorn
from services.api.main import create_app
from services.api.settings import Settings

from suresight_core.ring.settings import RingSettings


def main() -> None:
    """Start the API service on its configured internal listener."""
    settings = Settings.load()
    ring_settings = RingSettings.load()
    uvicorn.run(
        create_app(settings, ring_settings=ring_settings),
        host=settings.health_host,
        port=settings.health_port,
        workers=1,
    )


if __name__ == "__main__":
    main()
