"""Run the ingress API health listener."""

import uvicorn
from services.api.main import app
from services.api.settings import Settings


def main() -> None:
    """Start the API service on its configured internal listener."""
    settings = Settings.load()
    uvicorn.run(app, host=settings.health_host, port=settings.health_port)


if __name__ == "__main__":
    main()
