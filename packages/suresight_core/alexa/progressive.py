"""Alexa Progressive Response API client."""

from __future__ import annotations

import json
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class AlexaProgressiveResponseError(RuntimeError):
    """Alexa rejected or did not receive a Progressive Response."""


ProgressiveRequest = Callable[[str, str, bytes], int]


class AlexaProgressiveClient:
    """Send a bounded Alexa interim response using the request-scoped token."""

    def __init__(self, request: ProgressiveRequest | None = None) -> None:
        self._request = request or _request

    def speak(self, endpoint: str, access_token: str, request_id: str, speech: str) -> None:
        """Ask Alexa to speak a short processing update while the skill runs."""
        base_url = _validated_endpoint(endpoint)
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


def _validated_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    allowed = {"api.amazonalexa.com", "api.eu.amazonalexa.com", "api.fe.amazonalexa.com"}
    if (
        parsed.scheme != "https"
        or parsed.hostname not in allowed
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Alexa API endpoint is not an approved regional endpoint")
    return f"https://{parsed.hostname}"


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
        with urlopen(request, timeout=2.0) as response:
            return response.status
    except HTTPError as error:
        return error.code
    except (URLError, TimeoutError) as error:
        raise AlexaProgressiveResponseError("Alexa Progressive Response request failed") from error
