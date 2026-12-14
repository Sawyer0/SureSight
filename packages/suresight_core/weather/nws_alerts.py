"""National Weather Service point and active-alert API client."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

NWS_API_ROOT = "https://api.weather.gov"
NWS_TIMEOUT_SECONDS = 10


@dataclass(frozen=True, slots=True)
class GridPoint:
    """NWS forecast-office grid mapping for one home coordinate."""

    office: str
    x: int
    y: int


@dataclass(frozen=True, slots=True)
class SevereAlert:
    """A severe or extreme active NWS alert safe to summarize to the holder."""

    event: str
    headline: str
    severity: str
    identifier: str


JsonGetter = Callable[[str, str], Mapping[str, object]]


def get_json(
    url: str,
    user_agent: str,
    *,
    feature_flags: tuple[str, ...] = (),
) -> Mapping[str, object]:
    """Fetch one NWS JSON document with the configured User-Agent and feature flags."""
    headers = {"Accept": "application/geo+json", "User-Agent": user_agent}
    if feature_flags:
        headers["Feature-Flags"] = ",".join(feature_flags)
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=NWS_TIMEOUT_SECONDS) as response:
            decoded = json.loads(response.read())
    except (URLError, TimeoutError, json.JSONDecodeError) as error:
        raise RuntimeError("NWS request failed") from error
    if not isinstance(decoded, dict):
        raise RuntimeError("NWS returned a non-object JSON response")
    return cast(dict[str, object], decoded)


def fetch_grid_point(
    latitude: float, longitude: float, user_agent: str, getter: JsonGetter = get_json
) -> GridPoint:
    """Resolve the NWS /points mapping for a validated coordinate pair."""
    _validate_coordinates(latitude, longitude)
    payload = getter(f"{NWS_API_ROOT}/points/{latitude:.5f},{longitude:.5f}", user_agent)
    properties = _object_property(payload, "properties")
    office = properties.get("gridId")
    x = properties.get("gridX")
    y = properties.get("gridY")
    if (
        not isinstance(office, str)
        or not office
        or not isinstance(x, int)
        or not isinstance(y, int)
    ):
        raise RuntimeError("NWS /points response is missing its gridpoint mapping")
    return GridPoint(office=office, x=x, y=y)


def fetch_severe_alerts(
    latitude: float, longitude: float, user_agent: str, getter: JsonGetter = get_json
) -> tuple[SevereAlert, ...]:
    """Return active severe and extreme alerts covering a coordinate."""
    _validate_coordinates(latitude, longitude)
    query = urlencode({"point": f"{latitude:.5f},{longitude:.5f}"})
    payload = getter(f"{NWS_API_ROOT}/alerts/active?{query}", user_agent)
    raw_features = payload.get("features")
    if not isinstance(raw_features, list):
        raise RuntimeError("NWS active-alert response is missing features")
    alerts: list[SevereAlert] = []
    features = cast(list[object], raw_features)
    for raw_feature in features:
        if not isinstance(raw_feature, dict):
            raise RuntimeError("NWS active-alert response contains an invalid feature")
        feature = cast(dict[str, object], raw_feature)
        properties = _object_property(feature, "properties")
        severity = properties.get("severity")
        status = properties.get("status")
        event = properties.get("event")
        identifier = properties.get("id") or feature.get("id")
        headline = properties.get("headline")
        if severity not in {"Severe", "Extreme"} or status != "Actual":
            continue
        if (
            not isinstance(event, str)
            or not event
            or not isinstance(identifier, str)
            or not identifier
            or not isinstance(headline, str)
            or not headline
            or not isinstance(severity, str)
        ):
            raise RuntimeError("NWS severe alert is missing identifying fields")
        alerts.append(SevereAlert(event, headline, severity, identifier))
    return tuple(alerts)


def _object_property(value: Mapping[str, object], name: str) -> Mapping[str, object]:
    result = value.get(name)
    if not isinstance(result, dict):
        raise RuntimeError(f"NWS response is missing object property {name}")
    return cast(dict[str, object], result)


def _validate_coordinates(latitude: float, longitude: float) -> None:
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Weather coordinates are outside the valid range")
