ALTER TABLE app.users
    ADD COLUMN require_change_review BOOLEAN NOT NULL DEFAULT TRUE;
