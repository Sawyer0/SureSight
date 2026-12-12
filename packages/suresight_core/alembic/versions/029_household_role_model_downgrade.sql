DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM app.members
         WHERE is_person_at_home AND role IN ('holder', 'manager')
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade resident flags for holder or manager memberships without losing access levels'
            USING ERRCODE = '23514';
    END IF;
END
$$;

DROP TRIGGER members_preserve_accepted_holder ON app.members;
DROP TRIGGER homes_require_accepted_holder ON app.homes;
DROP FUNCTION app.check_household_holder_membership();
DROP FUNCTION app.assert_home_has_matching_holder(UUID);
DROP TRIGGER validate_accepted_holder_owner ON app.members;
DROP FUNCTION app.validate_accepted_holder_owner();
DROP INDEX app.uq_members_one_accepted_holder_per_home;
DROP INDEX app.uq_members_one_accepted_resident_per_home;
DROP INDEX app.uq_members_one_user_per_home;

ALTER TABLE app.members DROP CONSTRAINT members_role_check;

UPDATE app.members
   SET role = 'person_at_home'
 WHERE is_person_at_home;

ALTER TABLE app.members DROP COLUMN is_person_at_home;
ALTER TABLE app.members
    ADD CONSTRAINT members_role_check
    CHECK (role IN ('holder', 'manager', 'person_at_home', 'circle_member'));
