DROP TABLE app.ring_media_sessions;

ALTER TABLE app.devices
    DROP CONSTRAINT uq_devices_home_id;

ALTER TABLE app.ring_links
    DROP CONSTRAINT uq_ring_links_home_id;
