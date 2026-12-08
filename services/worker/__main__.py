"""Run the worker's private HTTP health listener."""

import uvicorn
from services.worker.main import app
from services.worker.settings import Settings


def main() -> None:
    """Start the worker health listener on its private port."""
    settings = Settings.load()
    uvicorn.run(app, host=settings.health_host, port=settings.health_port)


if __name__ == "__main__":
    main()
