ALTER TABLE app.unclaimed_ring_tokens
    ADD COLUMN ring_post_lease_id UUID,
    ADD COLUMN ring_post_lease_until TIMESTAMPTZ,
    ADD CONSTRAINT ck_unclaimed_ring_tokens_post_lease_pair
        CHECK ((ring_post_lease_id IS NULL) = (ring_post_lease_until IS NULL));
