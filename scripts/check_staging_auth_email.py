"""Request a sign-in code for the controlled staging inbox without logging it."""

from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def main() -> None:
    api_url = os.environ.get("SURESIGHT_STAGING_API_URL")
    test_email = os.environ.get("SURESIGHT_STAGING_TEST_EMAIL")
    if not api_url or not test_email:
        raise SystemExit("Staging API URL and controlled inbox configuration are required.")

    parsed_url = urlparse(api_url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "api.staging.suresight.app"
        or parsed_url.port is not None
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.path not in {"", "/"}
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise SystemExit("The authentication email check is restricted to the staging API host.")

    request = Request(
        f"{api_url.rstrip('/')}/auth/login",
        data=json.dumps({"email": test_email}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            if response.status != 202:
                raise SystemExit("Staging sign-in code request was not accepted.")
    except HTTPError as error:
        raise SystemExit(f"Staging sign-in code request failed with HTTP {error.code}.") from None
    except (TimeoutError, URLError):
        raise SystemExit("Staging sign-in code request could not reach the API.") from None

    print("Staging sign-in code request accepted; check the protected staging inbox.")


if __name__ == "__main__":
    main()
