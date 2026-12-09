"""Run the private MCP service health listener."""

import uvicorn
from services.mcp.main import create_app
from services.mcp.settings import Settings


def main() -> None:
    """Start the MCP service on its configured private listener."""
    settings = Settings.load()
    uvicorn.run(create_app(settings), host=settings.health_host, port=settings.health_port)


if __name__ == "__main__":
    main()
