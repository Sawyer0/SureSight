CREATE TABLE app.battery_watch_counters (
    home_id      UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id    UUID NOT NULL REFERENCES app.devices(id) ON DELETE CASCADE,
    window_start TIMESTAMPTZ NOT NULL,
    count        INT NOT NULL DEFAULT 0 CHECK (count >= 0),
    PRIMARY KEY (home_id, device_id, window_start)
);

WITH current_home_windows AS (
    SELECT id AS home_id,
           date_trunc('day', now() AT TIME ZONE timezone) AT TIME ZONE timezone AS window_start
    FROM app.homes
)
INSERT INTO app.battery_watch_counters (home_id, device_id, window_start, count)
SELECT camera.home_id, camera.id, counters.window_start, LEAST(MAX(counters.count), 12)
FROM app.usage_counters AS counters
JOIN current_home_windows AS windows
  ON windows.home_id = counters.home_id
 AND windows.window_start = counters.window_start
JOIN app.devices AS camera
  ON camera.home_id = counters.home_id AND camera.power_source = 'battery'
WHERE counters.kind = 'battery_watch'
GROUP BY camera.home_id, camera.id, counters.window_start
HAVING MAX(counters.count) > 0;
