"""Streaming offline Place and County Subdivision Gazetteer lookups."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from io import TextIOWrapper
from pathlib import Path
from typing import Literal
from zipfile import ZipFile

from suresight_core.weather.location_types import LocationSource, WeatherLocation

_DATA_DIR = Path(__file__).with_name("data")
_CROSSWALK_FILE = _DATA_DIR / "census_2020_place_by_county.txt"
_NAME_SUFFIXES = (
    " census designated place",
    " municipality",
    " borough",
    " village",
    " town",
    " city",
    " cdp",
)
_GAZETTEERS = {
    "place": "census_2026_place_national.zip",
    "cousub": "census_2026_cousubs_national.zip",
    "county": "census_2026_counties_national.zip",
}


def search_town(town: str, state: str) -> tuple[WeatherLocation, ...]:
    """Search Places first, then County Subdivisions, from offline files."""
    place_matches = _matching_gazetteer_rows("place", town, state)
    if place_matches:
        place_by_geoid = {row["GEOID"]: row for row in place_matches}
        matches: list[WeatherLocation] = []
        if not _CROSSWALK_FILE.is_file():
            raise FileNotFoundError("Census 2020 place-to-county crosswalk is missing")
        with _CROSSWALK_FILE.open(encoding="utf-8", newline="") as crosswalk_file:
            for county in csv.DictReader(crosswalk_file, delimiter="|"):
                geoid = county["STATEFP"] + county["PLACEFP"]
                place = place_by_geoid.get(geoid)
                if place is None:
                    continue
                county_geoid = county["STATEFP"] + county["COUNTYFP"]
                matches.append(
                    _from_gazetteer(
                        "place",
                        place,
                        county_geoid=county_geoid,
                        county_name=county["COUNTYNAME"],
                    )
                )
        if matches:
            return tuple(matches)
    return _matching_subdivisions(town, state)


def select_gazetteer_location(
    source: str, geoid: str, county_geoid: str | None
) -> WeatherLocation | None:
    """Resolve a selected Place or County Subdivision record from Census files."""
    if source == "place":
        return _select_place(geoid, county_geoid)
    if source == "cousub":
        return _select_subdivision(geoid, county_geoid)
    return None


def _select_place(geoid: str, county_geoid: str | None) -> WeatherLocation | None:
    if county_geoid is None:
        return None
    place = next((row for row in _gazetteer_rows("place") if row.get("GEOID") == geoid), None)
    if place is None:
        return None
    if not _CROSSWALK_FILE.is_file():
        raise FileNotFoundError("Census 2020 place-to-county crosswalk is missing")
    with _CROSSWALK_FILE.open(encoding="utf-8", newline="") as crosswalk_file:
        for county in csv.DictReader(crosswalk_file, delimiter="|"):
            place_id = county["STATEFP"] + county["PLACEFP"]
            county_id = county["STATEFP"] + county["COUNTYFP"]
            if place_id == geoid and county_id == county_geoid:
                return _from_gazetteer(
                    "place",
                    place,
                    county_geoid=county_geoid,
                    county_name=county["COUNTYNAME"],
                )
    return None


def _select_subdivision(geoid: str, county_geoid: str | None) -> WeatherLocation | None:
    if county_geoid is None or geoid[:5] != county_geoid:
        return None
    subdivision = next(
        (row for row in _gazetteer_rows("cousub") if row.get("GEOID") == geoid), None
    )
    if subdivision is None:
        return None
    county = next(
        (row for row in _gazetteer_rows("county") if row.get("GEOID") == county_geoid), None
    )
    if county is None:
        raise RuntimeError(f"County subdivision {geoid} has no Census county row")
    return _from_gazetteer(
        "cousub", subdivision, county_geoid=county_geoid, county_name=county["NAME"]
    )


def _matching_gazetteer_rows(
    source: Literal["place", "cousub"], town: str, state: str
) -> list[dict[str, str]]:
    normalized_name = _search_name(town)
    normalized_state = state.strip().upper()
    return [
        row
        for row in _gazetteer_rows(source)
        if row.get("USPS", "").upper() == normalized_state
        and _search_name(row.get("NAME", "")) == normalized_name
    ]


def _matching_subdivisions(town: str, state: str) -> tuple[WeatherLocation, ...]:
    subdivisions = _matching_gazetteer_rows("cousub", town, state)
    county_geoids = {row["GEOID"][:5] for row in subdivisions}
    if not subdivisions:
        return ()
    county_names = {
        row["GEOID"]: row["NAME"]
        for row in _gazetteer_rows("county")
        if row.get("GEOID") in county_geoids
    }
    locations: list[WeatherLocation] = []
    for row in subdivisions:
        county_geoid = row["GEOID"][:5]
        county_name = county_names.get(county_geoid)
        if county_name is None:
            raise RuntimeError(f"County subdivision {row['GEOID']} has no Census county row")
        locations.append(
            _from_gazetteer(
                "cousub",
                row,
                county_geoid=county_geoid,
                county_name=county_name,
            )
        )
    return tuple(locations)


def _gazetteer_rows(source: str) -> Iterator[dict[str, str]]:
    filename = _GAZETTEERS[source]
    path = _DATA_DIR / filename
    if not path.is_file():
        raise FileNotFoundError(f"Required Census Gazetteer file is missing: {filename}")
    with ZipFile(path) as archive:
        members = [name for name in archive.namelist() if name.endswith(".txt")]
        if len(members) != 1:
            raise RuntimeError(f"Expected one text file in Census archive {filename}")
        with archive.open(members[0]) as data_file:
            reader = TextIOWrapper(data_file, encoding="utf-8", newline="")
            yield from csv.DictReader(reader, delimiter="|")


def _from_gazetteer(
    source: LocationSource,
    row: dict[str, str],
    *,
    county_geoid: str | None = None,
    county_name: str | None = None,
) -> WeatherLocation:
    return WeatherLocation(
        source=source,
        geoid=row["GEOID"],
        county_geoid=county_geoid,
        name=row.get("NAME", row["GEOID"]),
        state=row.get("USPS", ""),
        county_name=county_name,
        latitude=float(row["INTPTLAT"]),
        longitude=float(row["INTPTLONG"]),
        census_year=2026,
    )


def _search_name(name: str) -> str:
    """Normalize Gazetteer legal suffixes while preserving display names."""
    normalized = name.strip().casefold()
    changed = True
    while changed:
        changed = False
        for suffix in _NAME_SUFFIXES:
            if normalized.endswith(suffix):
                normalized = normalized[: -len(suffix)].strip()
                changed = True
                break
    return normalized
