DO $$
DECLARE
    duplicate_members TEXT;
    conflicting_homes TEXT;
BEGIN
    SELECT string_agg(
               format(
                   'home_id=%s user_id=%s member_id=%s role=%s invite_status=%s',
                   member.home_id,
                   member.user_id,
                   member.id,
                   member.role,
                   member.invite_status
               ),
               E'\n' ORDER BY member.home_id, member.user_id, member.id
           )
      INTO duplicate_members
      FROM app.members AS member
     WHERE member.user_id IS NOT NULL
       AND EXISTS (
           SELECT 1
             FROM app.members AS duplicate
            WHERE duplicate.home_id = member.home_id
              AND duplicate.user_id = member.user_id
              AND duplicate.id <> member.id
       );

    IF duplicate_members IS NOT NULL THEN
        RAISE EXCEPTION
            'Household role migration cannot preserve duplicate membership identities; consolidate every row before continuing:%',
            E'\n' || duplicate_members
            USING ERRCODE = '23514';
    END IF;

    SELECT string_agg(
               format(
                   'home_id=%s holder_user_id=%s accepted_holder_count=%s matching_holder_count=%s accepted_resident_count=%s',
                   home.id,
                   home.holder_user_id,
                   role_counts.accepted_holder_count,
                   role_counts.matching_holder_count,
                   role_counts.accepted_resident_count
               ),
               E'\n' ORDER BY home.id
           )
      INTO conflicting_homes
      FROM app.homes AS home
      CROSS JOIN LATERAL (
          SELECT count(*) FILTER (
                     WHERE member.role = 'holder'
                       AND member.invite_status = 'accepted'
                 ) AS accepted_holder_count,
                 count(*) FILTER (
                     WHERE member.role = 'holder'
                       AND member.invite_status = 'accepted'
                       AND member.user_id = home.holder_user_id
                 ) AS matching_holder_count,
                 count(*) FILTER (
                     WHERE member.role = 'person_at_home'
                       AND member.invite_status = 'accepted'
                 ) AS accepted_resident_count
            FROM app.members AS member
           WHERE member.home_id = home.id
      ) AS role_counts
     WHERE role_counts.accepted_holder_count <> 1
        OR role_counts.matching_holder_count <> 1
        OR role_counts.accepted_resident_count > 1;

    IF conflicting_homes IS NOT NULL THEN
        RAISE EXCEPTION
            'Household role migration found conflicting home membership counts:%',
            E'\n' || conflicting_homes
            USING ERRCODE = '23514';
    END IF;
END
$$;

ALTER TABLE app.members ADD COLUMN is_person_at_home BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE app.members DROP CONSTRAINT members_role_check;

UPDATE app.members
   SET is_person_at_home = (role = 'person_at_home'),
       role = CASE WHEN role = 'person_at_home' THEN 'circle_member' ELSE role END;

ALTER TABLE app.members
    ADD CONSTRAINT members_role_check
    CHECK (role IN ('holder', 'manager', 'circle_member'));

CREATE UNIQUE INDEX uq_members_one_user_per_home
    ON app.members (user_id, home_id);

CREATE UNIQUE INDEX uq_members_one_accepted_resident_per_home
    ON app.members (home_id)
    WHERE invite_status = 'accepted' AND is_person_at_home;

CREATE UNIQUE INDEX uq_members_one_accepted_holder_per_home
    ON app.members (home_id)
    WHERE invite_status = 'accepted' AND role = 'holder';

CREATE FUNCTION app.validate_accepted_holder_owner()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    expected_holder_user_id UUID;
BEGIN
    IF NEW.role = 'holder' AND NEW.invite_status = 'accepted' THEN
        SELECT home.holder_user_id
          INTO expected_holder_user_id
          FROM app.homes AS home
         WHERE home.id = NEW.home_id;

        IF NEW.user_id IS DISTINCT FROM expected_holder_user_id THEN
            RAISE EXCEPTION
                'Accepted holder membership for home % must match holder_user_id',
                NEW.home_id
                USING ERRCODE = '23514';
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER validate_accepted_holder_owner
    BEFORE INSERT OR UPDATE ON app.members
    FOR EACH ROW EXECUTE FUNCTION app.validate_accepted_holder_owner();

CREATE FUNCTION app.assert_home_has_matching_holder(target_home_id UUID)
RETURNS VOID
LANGUAGE plpgsql
AS $$
DECLARE
    accepted_holder_count BIGINT;
    matching_holder_count BIGINT;
BEGIN
    SELECT count(member.id),
           count(member.id) FILTER (WHERE member.user_id = home.holder_user_id)
      INTO accepted_holder_count, matching_holder_count
      FROM app.homes AS home
      LEFT JOIN app.members AS member
        ON member.home_id = home.id
       AND member.role = 'holder'
       AND member.invite_status = 'accepted'
     WHERE home.id = target_home_id
     GROUP BY home.holder_user_id;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    IF accepted_holder_count <> 1 OR matching_holder_count <> 1 THEN
        RAISE EXCEPTION
            'Home % requires exactly one accepted holder matching holder_user_id (found %, matching %)',
            target_home_id, accepted_holder_count, matching_holder_count
            USING ERRCODE = '23514';
    END IF;
END;
$$;

CREATE FUNCTION app.check_household_holder_membership()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_TABLE_NAME = 'homes' THEN
        IF TG_OP <> 'DELETE' THEN
            PERFORM app.assert_home_has_matching_holder(NEW.id);
        END IF;
    ELSE
        IF TG_OP <> 'INSERT' THEN
            PERFORM app.assert_home_has_matching_holder(OLD.home_id);
        END IF;
        IF TG_OP <> 'DELETE' THEN
            PERFORM app.assert_home_has_matching_holder(NEW.home_id);
        END IF;
    END IF;

    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER homes_require_accepted_holder
    AFTER INSERT OR UPDATE OR DELETE ON app.homes
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION app.check_household_holder_membership();

CREATE CONSTRAINT TRIGGER members_preserve_accepted_holder
    AFTER INSERT OR UPDATE OR DELETE ON app.members
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION app.check_household_holder_membership();
