"""The app stream carries URL-mode human approval requests to the companion UI."""

from langgraph.types import Interrupt
from services.agent.chat_events import confirmation_url_part


def test_extracts_url_mode_confirmation_from_agent_interrupt() -> None:
    event = {
        "type": "updates",
        "data": {
            "__interrupt__": [
                Interrupt(
                    value={
                        "type": "mcp_elicitation",
                        "requests": [
                            {
                                "mode": "url",
                                "message": "Review this change",
                                "url": "https://app.example.test/confirm/00000000-0000-4000-8000-000000000001",
                            }
                        ],
                    }
                )
            ]
        },
    }

    assert confirmation_url_part(event) == {
        "message": "Review this change",
        "url": "https://app.example.test/confirm/00000000-0000-4000-8000-000000000001",
    }


def test_ignores_non_url_or_non_mcp_interrupts() -> None:
    event = {
        "type": "updates",
        "data": {
            "__interrupt__": [
                Interrupt(value={"type": "other", "requests": []}),
                Interrupt(
                    value={
                        "type": "mcp_elicitation",
                        "requests": [{"mode": "form", "message": "Review this"}],
                    }
                ),
            ]
        },
    }

    assert confirmation_url_part(event) is None
