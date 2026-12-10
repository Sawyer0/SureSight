ALTER TABLE app.watches
    DROP COLUMN start_notified_at;

ALTER TABLE app.homes
    DROP CONSTRAINT homes_weather_grid_cache_complete,
    DROP CONSTRAINT homes_weather_coordinates_pair,
    DROP COLUMN weather_grid_checked_at,
    DROP COLUMN weather_grid_y,
    DROP COLUMN weather_grid_x,
    DROP COLUMN weather_grid_office,
    DROP COLUMN weather_longitude,
    DROP COLUMN weather_latitude;
