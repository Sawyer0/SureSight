"""Resolve owner-selected Census locations before making a change confirmation."""

from __future__ import annotations

from typing import cast

from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool

from suresight_core.weather.location import (
    WeatherLocation,
    lookup_zcta,
    search_town,
    select_location,
)


def prepare_weather_location(
    pool: ConnectionPool[Connection[tuple[object, ...]]],
    changes: list[dict[str, object]],
) -> list[dict[str, object]] | ToolResult:
    """Resolve a ZIP or town from the offline catalog without mutating home data."""
    prepared = [dict(change) for change in changes]
    candidate_indexes = [index for index, change in enumerate(prepared) if _has_weather_zip(change)]
    if not candidate_indexes:
        return prepared
    if len(candidate_indexes) != 1:
        return ToolResult(
            content="VALIDATION: set_storm_check with a ZIP can appear only once per change batch",
            is_error=True,
        )
    index = candidate_indexes[0]
    params = dict(cast(dict[str, object], prepared[index]["params"]))
    selected = _selected_location(pool, params) if _has_selection(params) else None
    if isinstance(selected, ToolResult):
        return selected
    if selected is None:
        selected = _resolve_location(pool, params)
    if isinstance(selected, ToolResult):
        return selected
    params.update(selected.selection_fields())
    prepared[index]["params"] = params
    return prepared


def _has_weather_zip(change: dict[str, object]) -> bool:
    params = change.get("params")
    return change.get("type") == "set_storm_check" and isinstance(params, dict) and "zip" in params


def _has_selection(params: dict[str, object]) -> bool:
    return any(
        params.get(field) is not None
        for field in ("location_source", "location_geoid", "location_county_geoid")
    )


def _selected_location(
    pool: ConnectionPool[Connection[tuple[object, ...]]], params: dict[str, object]
) -> WeatherLocation | ToolResult | None:
    source, geoid, county_geoid = (
        params.get("location_source"),
        params.get("location_geoid"),
        params.get("location_county_geoid"),
    )
    if not isinstance(source, str) or not isinstance(geoid, str):
        return ToolResult(
            content="VALIDATION: include the selected Census source and GEOID", is_error=True
        )
    if county_geoid is not None and not isinstance(county_geoid, str):
        return ToolResult(content="VALIDATION: selected county GEOID is invalid", is_error=True)
    if source == "zcta":
        params.pop("location_county_geoid", None)
        county_geoid = None
    zip_code = _zip_prefix(params)
    with pool.connection() as connection:
        selected = select_location(connection, source, geoid, county_geoid)
        if selected is None:
            return ToolResult(
                content="VALIDATION: selected Census location is not in the local catalog",
                is_error=True,
            )
        if source == "zcta":
            if geoid != zip_code:
                return ToolResult(
                    content="VALIDATION: selected ZCTA does not match the entered ZIP",
                    is_error=True,
                )
            return selected
        if lookup_zcta(connection, zip_code) is not None:
            return ToolResult(
                content="VALIDATION: this ZIP has a Census ZCTA; use its centroid instead",
                is_error=True,
            )
        town, state = params.get("town"), params.get("state")
        if not isinstance(town, str) or not isinstance(state, str):
            return ToolResult(
                content="VALIDATION: provide town and state for the selected location",
                is_error=True,
            )
        if selected not in search_town(town, state):
            return ToolResult(
                content="VALIDATION: selected candidate does not match the entered town and state",
                is_error=True,
            )
    return selected


def _resolve_location(
    pool: ConnectionPool[Connection[tuple[object, ...]]], params: dict[str, object]
) -> WeatherLocation | ToolResult:
    zip_code = _zip_prefix(params)
    with pool.connection() as connection:
        zcta = lookup_zcta(connection, zip_code)
        if zcta is not None:
            return zcta
        town, state = params.get("town"), params.get("state")
        if not isinstance(town, str) or not isinstance(state, str):
            return ToolResult(
                content=(
                    "This ZIP has no Census ZCTA. Ask the owner for the town and state "
                    "before proposing this change."
                )
            )
        matches = search_town(town, state)
    if not matches:
        return ToolResult(
            content="No Census place or county subdivision matches that town and state."
        )
    if len(matches) > 1:
        return ToolResult(content=_candidate_prompt(matches))
    if len(matches) == 1:
        return matches[0]
    raise RuntimeError("Town search returned no matches after the empty-result check")


def _zip_prefix(params: dict[str, object]) -> str:
    value = params.get("zip")
    if not isinstance(value, str):
        raise RuntimeError("Validated storm-check ZIP changed type")
    return value.split("-", maxsplit=1)[0]


def _candidate_prompt(candidates: tuple[WeatherLocation, ...]) -> str:
    """Show each duplicate Census match with county and stable selection fields."""
    lines = ["Several Census matches were found. Ask the owner to choose one:"]
    for candidate in candidates:
        county_label = candidate.county_name or "county not listed"
        lines.append(
            f"- {candidate.name}, {county_label}, {candidate.state} "
            f"[source={candidate.source}, geoid={candidate.geoid}, "
            f"county_geoid={candidate.county_geoid or ''}]"
        )
    return "\n".join(lines)
