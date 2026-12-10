WITH home_daily_totals AS (
    SELECT home_id, window_start, LEAST(SUM(count), 12) AS count
    FROM app.battery_watch_counters
    GROUP BY home_id, window_start
)
INSERT INTO app.usage_counters (home_id, member_id, kind, window_start, count)
SELECT totals.home_id, holder.id, 'battery_watch', totals.window_start, totals.count
FROM home_daily_totals AS totals
JOIN LATERAL (
    SELECT id FROM app.members
    WHERE home_id = totals.home_id AND role = 'holder'
    ORDER BY id LIMIT 1
) AS holder ON TRUE
ON CONFLICT (home_id, member_id, kind, window_start)
DO UPDATE SET count = GREATEST(app.usage_counters.count, EXCLUDED.count);

DROP TABLE app.battery_watch_counters;
