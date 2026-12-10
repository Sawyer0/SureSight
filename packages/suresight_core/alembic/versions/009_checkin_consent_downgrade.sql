DROP TABLE app.home_consents;
ALTER TABLE app.homes DROP COLUMN checkins_enabled;
UPDATE app.check_ins SET status = 'scheduled' WHERE status IN ('away', 'later_used');
ALTER TABLE app.check_ins DROP CONSTRAINT ck_check_ins_status;
ALTER TABLE app.check_ins ADD CONSTRAINT check_ins_status_check
    CHECK (status IN ('scheduled', 'prompted', 'confirmed', 'missed', 'canceled'));
