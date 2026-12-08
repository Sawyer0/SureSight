"""Run the agent service health listener."""

import uvicorn
from services.agent.main import app
from services.agent.settings import Settings


def main() -> None:
    """Start the agent service on its configured internal listener."""
    settings = Settings.load()
    uvicorn.run(app, host=settings.health_host, port=settings.health_port)


if __name__ == "__main__":
    main()
