CREATE TABLE app.live_camera_sessions (
    ticket_id           TEXT PRIMARY KEY,
    user_id             UUID NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    member_id           UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    home_id             UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id           UUID NOT NULL REFERENCES app.devices(id) ON DELETE CASCADE,
    role                TEXT NOT NULL CHECK (role IN (
                            'holder', 'manager', 'person_at_home', 'circle_member'
                        )),
    ticket_expires_at   TIMESTAMPTZ NOT NULL,
    ticket_used_at      TIMESTAMPTZ,
    session_id          UUID UNIQUE,
    ring_link_id        UUID REFERENCES app.ring_links(id) ON DELETE SET NULL,
    ring_location_url   TEXT,
    status              TEXT NOT NULL DEFAULT 'issued' CHECK (status IN (
                            'issued', 'starting', 'active', 'closed', 'failed'
                        )),
    opened_at           TIMESTAMPTZ,
    close_at            TIMESTAMPTZ,
    closed_at           TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((status = 'active') = (ring_location_url IS NOT NULL)),
    CHECK ((status IN ('active', 'closed')) = (session_id IS NOT NULL))
);

CREATE INDEX live_camera_sessions_due_close_idx
    ON app.live_camera_sessions (close_at)
    WHERE status = 'active';

GRANT SELECT, INSERT, UPDATE, DELETE ON app.live_camera_sessions TO suresight_rw;
REVOKE ALL ON app.live_camera_sessions FROM suresight_ro;
