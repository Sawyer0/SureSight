DROP TABLE app.phone_verification_rate_limits;
DROP TABLE app.phone_verification_challenges;
DROP TRIGGER clear_phone_verification_on_change ON app.users;
DROP FUNCTION app.clear_phone_verification_on_change();
ALTER TABLE app.users DROP COLUMN phone_verified_at;
