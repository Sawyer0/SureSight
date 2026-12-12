CREATE TABLE app.home_activity_events (
    id UUID PRIMARY KEY,
    home_id UUID REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id UUID REFERENCES app.devices(id) ON DELETE SET NULL,
    ring_webhook_event_id UUID NOT NULL UNIQUE
        REFERENCES app.ring_webhook_events(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL CHECK (source_type = 'ring_event'),
    event_type TEXT NOT NULL,
    event_subtype TEXT,
    provider_event_id TEXT,
    provider_request_id TEXT,
    provider_device_id TEXT,
    provider_timestamp TEXT,
    occurred_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL
);

INSERT INTO app.home_activity_events (
    id, home_id, device_id, ring_webhook_event_id, source_type,
    event_type, event_subtype, provider_event_id, provider_request_id,
    provider_device_id, provider_timestamp, occurred_at, received_at
)
SELECT gen_random_uuid(),
       link.home_id,
       device.id,
       webhook.id,
       'ring_event',
       webhook.event_type,
       CASE WHEN jsonb_typeof(webhook.payload #> '{data,attributes,sub_type}') = 'string'
            THEN webhook.payload #>> '{data,attributes,sub_type}' END,
       CASE WHEN jsonb_typeof(webhook.payload #> '{data,id}') = 'string'
            THEN webhook.payload #>> '{data,id}' END,
       CASE WHEN jsonb_typeof(webhook.payload #> '{meta,request_id}') = 'string'
            THEN webhook.payload #>> '{meta,request_id}' END,
       CASE WHEN jsonb_typeof(webhook.payload #> '{data,attributes,source}') = 'string'
            THEN webhook.payload #>> '{data,attributes,source}' END,
       CASE WHEN jsonb_typeof(webhook.payload #> '{data,attributes,timestamp}') = 'string'
            THEN webhook.payload #>> '{data,attributes,timestamp}' END,
       webhook.received_at,
       webhook.received_at
  FROM app.ring_webhook_events AS webhook
  LEFT JOIN LATERAL (
      SELECT ring_link.home_id
        FROM app.ring_links AS ring_link
       WHERE ring_link.ring_account_id = webhook.ring_account_id
         AND ring_link.status = 'active'
       ORDER BY ring_link.id
       LIMIT 1
  ) AS link ON TRUE
  LEFT JOIN app.devices AS device
    ON device.home_id = link.home_id
   AND device.ring_device_id = CASE
       WHEN jsonb_typeof(webhook.payload #> '{data,attributes,source}') = 'string'
       THEN webhook.payload #>> '{data,attributes,source}'
   END;

CREATE INDEX idx_home_activity_events_home_time
    ON app.home_activity_events (home_id, occurred_at DESC, id DESC);

CREATE INDEX idx_home_activity_events_device_time
    ON app.home_activity_events (device_id, occurred_at DESC, id DESC);

CREATE INDEX idx_home_activity_events_type_subtype
    ON app.home_activity_events (event_type, event_subtype);

GRANT SELECT, INSERT ON app.home_activity_events TO suresight_rw;
GRANT SELECT ON app.home_activity_events TO suresight_ro;
