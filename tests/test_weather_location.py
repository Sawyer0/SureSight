"""Offline Gazetteer matching preserves county-level owner choices."""

from __future__ import annotations

from suresight_core.weather.location import search_town


def test_place_matches_return_every_2020_crosswalk_county() -> None:
    """New York City stays five selectable place-by-county matches."""
    matches = search_town("New York", "ny")

    assert len(matches) == 5
    assert {match.source for match in matches} == {"place"}
    assert {match.geoid for match in matches} == {"3651000"}
    assert {match.county_name for match in matches} == {
        "Bronx County",
        "Kings County",
        "New York County",
        "Queens County",
        "Richmond County",
    }
    assert len({match.county_geoid for match in matches}) == 5


def test_county_subdivision_is_searched_when_no_place_matches() -> None:
    """A New England town absent from Places resolves through County Subdivisions."""
    matches = search_town("New Braintree", "MA")

    assert len(matches) == 1
    assert matches[0].source == "cousub"
    assert matches[0].county_geoid == matches[0].geoid[:5]
    assert matches[0].county_name == "Worcester County"
