ALTER TABLE app.homes
    ADD COLUMN weather_latitude DOUBLE PRECISION,
    ADD COLUMN weather_longitude DOUBLE PRECISION,
    ADD COLUMN weather_grid_office TEXT,
    ADD COLUMN weather_grid_x INTEGER,
    ADD COLUMN weather_grid_y INTEGER,
    ADD COLUMN weather_grid_checked_at TIMESTAMPTZ,
    ADD CONSTRAINT homes_weather_coordinates_pair CHECK (
        (weather_latitude IS NULL AND weather_longitude IS NULL)
        OR (weather_latitude BETWEEN -90 AND 90 AND weather_longitude BETWEEN -180 AND 180)
    ),
    ADD CONSTRAINT homes_weather_grid_cache_complete CHECK (
        (weather_grid_office IS NULL AND weather_grid_x IS NULL AND weather_grid_y IS NULL)
        OR (weather_grid_office IS NOT NULL AND weather_grid_x IS NOT NULL
            AND weather_grid_y IS NOT NULL AND weather_grid_checked_at IS NOT NULL)
    );

ALTER TABLE app.watches
    ADD COLUMN start_notified_at TIMESTAMPTZ;
