"""Shared Census weather location records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

LocationSource = Literal["zcta", "place", "cousub"]


@dataclass(frozen=True)
class WeatherLocation:
    """A Census centroid and the row identity used to select it."""

    source: LocationSource
    geoid: str
    county_geoid: str | None
    name: str
    state: str
    county_name: str | None
    latitude: float
    longitude: float
    census_year: int

    def selection_fields(self) -> dict[str, str | None]:
        """Return stable, non-coordinate fields to persist with a confirmed change."""
        fields: dict[str, str | None] = {
            "location_source": self.source,
            "location_geoid": self.geoid,
        }
        if self.county_geoid is not None:
            fields["location_county_geoid"] = self.county_geoid
        return fields
