DROP FUNCTION app.purge_home_account(UUID, UUID);

CREATE FUNCTION app.purge_home_account(
    p_home_id UUID,
    p_confirmation_id UUID
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = app, pg_temp
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM app.pending_confirmations pc
        JOIN app.members member ON member.id = pc.actor_member_id
        WHERE pc.id = p_confirmation_id
          AND pc.home_id = p_home_id
          AND pc.status = 'approved'
          AND pc.changes @> '[{"type": "delete_all_data"}]'::jsonb
          AND member.home_id = p_home_id
          AND member.role = 'holder'
          AND member.invite_status = 'accepted'
          AND member.user_id = ANY (
              SELECT approving_member.user_id
              FROM app.members approving_member
              WHERE approving_member.id = ANY (pc.approved_by_ids)
          )
    ) THEN
        RAISE EXCEPTION 'Unauthorized purge: missing approved holder delete_all_data confirmation (% / %)',
            p_home_id, p_confirmation_id;
    END IF;

    DELETE FROM app.worker_jobs
    WHERE home_id = p_home_id AND parent_job_id IS NOT NULL;

    DELETE FROM app.worker_jobs
    WHERE home_id = p_home_id AND parent_job_id IS NULL;

    DELETE FROM app.homes
    WHERE id = p_home_id;
END;
$$;

REVOKE ALL ON FUNCTION app.purge_home_account(UUID, UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.purge_home_account(UUID, UUID) TO suresight_account_purge;
