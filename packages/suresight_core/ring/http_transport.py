"""HTTP transport configuration for Ring API and media requests."""

from __future__ import annotations

from http.client import HTTPMessage
from typing import IO
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    ProxyHandler,
    Request,
    build_opener,
)

from suresight_core.ring.settings import RingSettings


def build_ring_http_opener(settings: RingSettings) -> OpenerDirector:
    """Build the configured Ring egress opener with credential-safe redirects."""
    proxy_url = (
        settings.static_egress_proxy_url.get_secret_value()
        if settings.static_egress_proxy_url is not None
        else None
    )
    proxies = {"https": proxy_url} if proxy_url is not None else {}
    return build_opener(
        ProxyHandler(proxies),
        RingRedirectHandler(settings.api_base_url),
    )


class RingRedirectHandler(HTTPRedirectHandler):
    """Remove Ring credentials before following redirects outside the API origin."""

    def __init__(self, api_base_url: str) -> None:
        self._api_origin = _url_origin(api_base_url)
        super().__init__()

    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and _url_origin(newurl) != self._api_origin:
            _remove_redirect_credentials(redirected)
        return redirected


def _url_origin(url: str) -> tuple[str, str, int | None]:
    """Return URL origin components used for redirect credential checks."""
    parsed = urlsplit(url)
    return parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port


def _remove_redirect_credentials(request: Request) -> None:
    """Remove sensitive Ring identity headers case-insensitively."""
    sensitive_headers = {"authorization", "hardware_id"}
    for header_store in (request.headers, request.unredirected_hdrs):
        for header_name in tuple(header_store):
            if header_name.casefold() in sensitive_headers:
                del header_store[header_name]
