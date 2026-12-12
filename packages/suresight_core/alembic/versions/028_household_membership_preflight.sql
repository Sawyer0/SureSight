DO $$
DECLARE
    conflict_report TEXT;
BEGIN
    WITH conflicts AS (
        SELECT member.home_id,
               member.user_id,
               'duplicate_membership_row'::TEXT AS issue,
               format(
                   'member_id=%s role=%s invite_status=%s can_look_in=%s gets=%s channels=%s quiet_hours=%s escalation_rank=%s',
                   member.id,
                   member.role,
                   member.invite_status,
                   member.can_look_in,
                   member.gets,
                   member.channels,
                   member.quiet_hours,
                   member.escalation_rank
               ) AS details
          FROM app.members AS member
         WHERE member.user_id IS NOT NULL
           AND EXISTS (
               SELECT 1
                 FROM app.members AS duplicate
                WHERE duplicate.home_id = member.home_id
                  AND duplicate.user_id = member.user_id
                  AND duplicate.id <> member.id
           )

        UNION ALL

        SELECT member.home_id,
               home.holder_user_id AS user_id,
               'multiple_accepted_holders'::TEXT AS issue,
               format(
                   'holder_member_ids=%s holder_user_ids=%s',
                   array_agg(member.id ORDER BY member.id),
                   array_agg(DISTINCT member.user_id ORDER BY member.user_id)
               ) AS details
          FROM app.homes AS home
          JOIN app.members AS member ON member.home_id = home.id
         WHERE member.role = 'holder'
           AND member.invite_status = 'accepted'
         GROUP BY member.home_id, home.holder_user_id
        HAVING count(*) > 1

        UNION ALL

        SELECT member.home_id,
               NULL::UUID AS user_id,
               'multiple_accepted_residents'::TEXT AS issue,
               format(
                   'resident_member_ids=%s resident_user_ids=%s',
                   array_agg(member.id ORDER BY member.id),
                   array_agg(DISTINCT member.user_id ORDER BY member.user_id)
               ) AS details
          FROM app.members AS member
         WHERE member.role = 'person_at_home'
           AND member.invite_status = 'accepted'
         GROUP BY member.home_id
        HAVING count(*) > 1

        UNION ALL

        SELECT member.home_id,
               member.user_id,
               'holder_owner_mismatch'::TEXT AS issue,
               format(
                   'member_id=%s expected_holder_user_id=%s actual_user_id=%s',
                   member.id,
                   home.holder_user_id,
                   member.user_id
               ) AS details
          FROM app.members AS member
          JOIN app.homes AS home ON home.id = member.home_id
         WHERE member.role = 'holder'
           AND member.invite_status = 'accepted'
           AND member.user_id IS DISTINCT FROM home.holder_user_id

        UNION ALL

        SELECT member.home_id,
               member.user_id,
               'conflicting_member_preferences'::TEXT AS issue,
               format(
                   'member_ids=%s conflicting_fields=%s',
                   array_agg(member.id ORDER BY member.id),
                   array_remove(
                       ARRAY[
                           CASE WHEN count(DISTINCT member.can_look_in) > 1
                                THEN 'can_look_in' END,
                           CASE WHEN count(DISTINCT member.gets) > 1
                                THEN 'gets' END,
                           CASE WHEN count(DISTINCT member.channels) > 1
                                THEN 'channels' END,
                           CASE WHEN count(DISTINCT member.quiet_hours)
                                         + (count(*) FILTER (WHERE member.quiet_hours IS NULL) > 0)::INT > 1
                                THEN 'quiet_hours' END,
                           CASE WHEN count(DISTINCT member.escalation_rank)
                                         + (count(*) FILTER (WHERE member.escalation_rank IS NULL) > 0)::INT > 1
                                THEN 'escalation_rank' END
                       ],
                       NULL
                   )
               ) AS details
          FROM app.members AS member
         WHERE member.user_id IS NOT NULL
         GROUP BY member.home_id, member.user_id
        HAVING count(*) > 1
           AND (
               count(DISTINCT member.can_look_in) > 1
               OR count(DISTINCT member.gets) > 1
               OR count(DISTINCT member.channels) > 1
               OR count(DISTINCT member.quiet_hours)
                      + (count(*) FILTER (WHERE member.quiet_hours IS NULL) > 0)::INT > 1
               OR count(DISTINCT member.escalation_rank)
                      + (count(*) FILTER (WHERE member.escalation_rank IS NULL) > 0)::INT > 1
           )
    )
    SELECT string_agg(
               format(
                   'issue=%s home_id=%s user_id=%s %s',
                   conflicts.issue,
                   conflicts.home_id,
                   COALESCE(conflicts.user_id::TEXT, 'null'),
                   conflicts.details
               ),
               E'\n' ORDER BY conflicts.home_id, conflicts.user_id NULLS FIRST, conflicts.issue
           )
      INTO conflict_report
      FROM conflicts;

    IF conflict_report IS NOT NULL THEN
        RAISE EXCEPTION
            'Household membership migration requires deliberate consolidation before continuing:%',
            E'\n' || conflict_report
            USING ERRCODE = '23514';
    END IF;
END
$$;
