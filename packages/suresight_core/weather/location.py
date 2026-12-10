"""Read seeded ZCTAs and resolve owner-selected Census locations."""

from __future__ import annotations

from typing import Literal

from psycopg import Connection

from suresight_core.weather.census_gazetteer import search_town, select_gazetteer_location
from suresight_core.weather.location_types import WeatherLocation

LocationSource = Literal["zcta", "place", "cousub"]
__all__ = ["LocationSource", "WeatherLocation", "lookup_zcta", "search_town", "select_location"]


def lookup_zcta(
    connection: Connection[tuple[object, ...]], zip_code: str
) -> WeatherLocation | None:
    """Return a seeded Census ZCTA centroid matching a five-digit ZIP."""
    row = connection.execute(
        """SELECT source, geoid, geography_name, state_abbr, latitude, longitude, census_year
           FROM app.weather_location_reference
           WHERE source = 'zcta' AND geoid = %s""",
        (zip_code,),
    ).fetchone()
    return _location_from_row(row)


def select_location(
    connection: Connection[tuple[object, ...]],
    source: str,
    geoid: str,
    county_geoid: str | None,
) -> WeatherLocation | None:
    """Resolve a selected candidate to its exact ZCTA or Gazetteer record."""
    if source == "zcta":
        if county_geoid is not None:
            return None
        return lookup_zcta(connection, geoid)
    return select_gazetteer_location(source, geoid, county_geoid)


def _location_from_row(row: tuple[object, ...] | None) -> WeatherLocation | None:
    if row is None:
        return None
    source, geoid, name, state, latitude, longitude, census_year = row
    if source != "zcta":
        raise RuntimeError("Census ZCTA lookup returned an unknown source")
    if not isinstance(geoid, str) or not isinstance(name, str) or not isinstance(state, str):
        raise RuntimeError("Census location reference returned invalid identifiers")
    if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
        raise RuntimeError("Census location reference returned invalid coordinates")
    if not isinstance(census_year, int):
        raise RuntimeError("Census location reference returned an invalid Census year")
    return WeatherLocation(
        source="zcta",
        geoid=geoid,
        county_geoid=None,
        name=name,
        state=state,
        county_name=None,
        latitude=float(latitude),
        longitude=float(longitude),
        census_year=census_year,
    )
