"""Deterministic tests for the NWS lookup boundary."""

from collections.abc import Mapping

import pytest

from suresight_core.weather.nws_alerts import (
    fetch_grid_point,
    fetch_severe_alerts,
)


class WeatherFixture:
    """Return fixed NWS documents and record requested URLs."""

    def __init__(self, documents: Mapping[str, Mapping[str, object]]) -> None:
        self.documents = documents
        self.urls: list[str] = []

    def __call__(self, url: str, user_agent: str) -> Mapping[str, object]:
        if not user_agent:
            raise AssertionError("NWS request omitted User-Agent")
        self.urls.append(url)
        return self.documents[url]


def test_fetch_grid_point_extracts_office_and_coordinates() -> None:
    fixture = WeatherFixture(
        {
            "https://api.weather.gov/points/40.12345,-73.12345": {
                "properties": {"gridId": "OKX", "gridX": 33, "gridY": 44}
            }
        }
    )

    point = fetch_grid_point(40.12345, -73.12345, "SureSight test/0.1", fixture)

    assert (point.office, point.x, point.y) == ("OKX", 33, 44)


def test_fetch_severe_alerts_filters_nonsevere_and_nonactual_events() -> None:
    fixture = WeatherFixture(
        {
            "https://api.weather.gov/alerts/active?point=40.00000%2C-73.00000": {
                "features": [
                    {
                        "id": "alert-severe",
                        "properties": {
                            "severity": "Severe",
                            "status": "Actual",
                            "event": "Severe Thunderstorm Warning",
                            "headline": "Severe thunderstorm warning",
                        },
                    },
                    {
                        "id": "alert-moderate",
                        "properties": {
                            "severity": "Moderate",
                            "status": "Actual",
                            "event": "Wind Advisory",
                            "headline": "Wind advisory",
                        },
                    },
                    {
                        "id": "alert-test",
                        "properties": {
                            "severity": "Extreme",
                            "status": "Test",
                            "event": "Test Warning",
                            "headline": "Test warning",
                        },
                    },
                ]
            }
        }
    )

    alerts = fetch_severe_alerts(40.0, -73.0, "SureSight test/0.1", fixture)

    assert [(alert.identifier, alert.severity) for alert in alerts] == [("alert-severe", "Severe")]


@pytest.mark.parametrize(("latitude", "longitude"), [(91.0, 0.0), (0.0, 181.0)])
def test_fetch_rejects_invalid_coordinates(latitude: float, longitude: float) -> None:
    fixture = WeatherFixture({})

    with pytest.raises(ValueError, match="outside the valid range"):
        fetch_grid_point(latitude, longitude, "SureSight test/0.1", fixture)

    assert fixture.urls == []
