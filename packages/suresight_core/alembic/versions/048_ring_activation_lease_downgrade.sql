ALTER TABLE app.unclaimed_ring_tokens
    DROP CONSTRAINT ck_unclaimed_ring_tokens_post_lease_pair,
    DROP COLUMN ring_post_lease_until,
    DROP COLUMN ring_post_lease_id;
