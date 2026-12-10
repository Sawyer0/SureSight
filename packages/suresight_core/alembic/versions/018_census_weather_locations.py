"""Seed offline Census locations and bind them to storm-check settings."""

from __future__ import annotations

import csv
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

from alembic import op

revision = "018_census_weather_locations"
down_revision = "017_worker_camera_weather"
branch_labels = None
depends_on = None

_DATA_DIR = Path(__file__).parents[2] / "weather" / "data"
_INSERT_SQL = """INSERT INTO app.weather_location_reference
    (source, geoid, geography_name, state_abbr, latitude, longitude, census_year)
    VALUES (%s, %s, %s, %s, %s, %s, %s)"""


def upgrade() -> None:
    """Create the immutable catalog and seed it from bundled Census files."""
    op.execute(
        """ALTER TABLE app.homes
           ADD COLUMN weather_location_source TEXT,
           ADD COLUMN weather_location_geoid TEXT,
           ADD COLUMN weather_location_county_geoid TEXT,
           ADD CONSTRAINT homes_weather_location_selection_complete CHECK (
               (weather_location_source IS NULL AND weather_location_geoid IS NULL
                AND weather_location_county_geoid IS NULL)
               OR (weather_location_source = 'zcta' AND weather_location_geoid IS NOT NULL
                   AND weather_location_county_geoid IS NULL)
               OR (weather_location_source = 'place' AND weather_location_geoid IS NOT NULL
                   AND weather_location_county_geoid IS NOT NULL)
               OR (weather_location_source = 'cousub' AND weather_location_geoid IS NOT NULL
                   AND weather_location_county_geoid IS NOT NULL)
           )"""
    )
    op.execute(
        """CREATE TABLE app.weather_location_reference (
               source TEXT NOT NULL CHECK (source = 'zcta'),
               geoid TEXT PRIMARY KEY CHECK (geoid ~ '^[0-9]{5}$'),
               geography_name TEXT NOT NULL,
               state_abbr TEXT NOT NULL,
               latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
               longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
               census_year SMALLINT NOT NULL CHECK (census_year = 2026)
           )"""
    )
    op.execute("REVOKE ALL ON app.weather_location_reference FROM PUBLIC")
    op.execute("GRANT SELECT ON app.weather_location_reference TO suresight_ro")
    op.execute("GRANT SELECT ON app.weather_location_reference TO suresight_rw")
    connection = op.get_bind()
    connection.exec_driver_sql(_INSERT_SQL, _census_rows())


def downgrade() -> None:
    """Remove the reference catalog and saved Census selection metadata."""
    op.execute("DROP TABLE app.weather_location_reference")
    op.execute(
        """ALTER TABLE app.homes
           DROP CONSTRAINT homes_weather_location_selection_complete,
           DROP COLUMN weather_location_source,
           DROP COLUMN weather_location_geoid,
           DROP COLUMN weather_location_county_geoid"""
    )


def _census_rows() -> list[tuple[object, ...]]:
    """Read only the approximately 33,000 ZCTA rows into the small reference table."""
    rows: list[tuple[object, ...]] = []
    for row in _read_gazetteer("census_2026_zcta_national.zip"):
        geoid = row["GEOID"]
        rows.append(
            (
                "zcta",
                geoid,
                geoid,
                "",
                float(row["INTPTLAT"]),
                float(row["INTPTLONG"]),
                2026,
            )
        )
    if not rows:
        raise RuntimeError("Census location seed produced no rows")
    return rows


def _read_gazetteer(filename: str) -> list[dict[str, str]]:
    path = _DATA_DIR / filename
    if not path.is_file():
        raise FileNotFoundError(f"Required Census Gazetteer file is missing: {filename}")
    with ZipFile(path) as archive:
        members = [name for name in archive.namelist() if name.endswith(".txt")]
        if len(members) != 1:
            raise RuntimeError(f"Expected one text file in Census archive {filename}")
        with archive.open(members[0]) as data_file:
            reader = TextIOWrapper(data_file, encoding="utf-8", newline="")
            return list(csv.DictReader(reader, delimiter="|"))
