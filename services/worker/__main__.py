"""Run the worker's private HTTP health listener."""

import uvicorn
from services.worker.main import create_app
from services.worker.settings import Settings

from suresight_core.ring.settings import RingSettings


def main() -> None:
    """Start the worker health listener on its private port."""
    settings = Settings.load()
    ring_settings = RingSettings.load()
    app = create_app(settings, ring_settings=ring_settings)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.health_host,
            port=settings.health_port,
        )
    )
    app.state.uvicorn_server = server
    server.run()
    if app.state.worker_fatal_loop is not None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
