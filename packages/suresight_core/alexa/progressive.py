"""Alexa Progressive Response API client."""

from __future__ import annotations

import json
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from suresight_core.alexa.endpoints import validated_alexa_endpoint
from suresight_core.domain.errors import SureSightError
from suresight_core.telemetry import client_span


class AlexaProgressiveResponseError(SureSightError):
    """Alexa rejected or did not receive a Progressive Response."""

    def __init__(self, message: str) -> None:
        super().__init__("ALEXA_PROGRESSIVE_RESPONSE_FAILED", message)


ProgressiveRequest = Callable[[str, str, bytes], int]


class AlexaProgressiveClient:
    """Send a bounded Alexa interim response using the request-scoped token."""

    def __init__(self, request: ProgressiveRequest | None = None) -> None:
        self._request = request or _request

    def speak(self, endpoint: str, access_token: str, request_id: str, speech: str) -> None:
        """Ask Alexa to speak a short processing update while the skill runs."""
        base_url = validated_alexa_endpoint(endpoint)
        if not access_token or not request_id or not speech:
            raise ValueError("Progressive response token, request ID, and speech are required")
        payload = json.dumps(
            {
                "header": {"requestId": request_id},
                "directive": {
                    "type": "VoicePlayer.Speak",
                    "speech": f"<speak>{speech}</speak>",
                },
            }
        ).encode("utf-8")
        status = self._request(base_url, access_token, payload)
        if status != 204:
            raise AlexaProgressiveResponseError(
                f"Alexa Progressive Response returned status {status}"
            )


def _request(endpoint: str, token: str, body: bytes) -> int:
    request = Request(
        f"{endpoint}/v1/directives",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with client_span("alexa.progressive_response"), urlopen(request, timeout=2.0) as response:
            return response.status
    except HTTPError as error:
        return error.code
    except (URLError, TimeoutError) as error:
        raise AlexaProgressiveResponseError("Alexa Progressive Response request failed") from error
