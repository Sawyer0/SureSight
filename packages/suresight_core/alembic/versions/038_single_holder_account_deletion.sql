DROP FUNCTION app.purge_home_account(UUID, UUID);

CREATE FUNCTION app.purge_home_account(
    p_home_id UUID,
    p_holder_user_id UUID
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = app, pg_temp
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM app.homes home
        JOIN app.members member ON member.home_id = home.id
        WHERE home.id = p_home_id
          AND home.holder_user_id = p_holder_user_id
          AND member.user_id = p_holder_user_id
          AND member.role = 'holder'
          AND member.invite_status = 'accepted'
    ) THEN
        RAISE EXCEPTION 'Unauthorized purge: verified user is not the accepted home holder (% / %)',
            p_home_id, p_holder_user_id;
    END IF;

    DELETE FROM app.worker_jobs
    WHERE home_id = p_home_id AND parent_job_id IS NOT NULL;

    DELETE FROM app.worker_jobs
    WHERE home_id = p_home_id AND parent_job_id IS NULL;

    DELETE FROM app.homes
    WHERE id = p_home_id;

    DELETE FROM app.users
    WHERE id = p_holder_user_id
      AND NOT EXISTS (
          SELECT 1 FROM app.homes WHERE holder_user_id = p_holder_user_id
      );
END;
$$;

REVOKE ALL ON FUNCTION app.purge_home_account(UUID, UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.purge_home_account(UUID, UUID) TO suresight_account_purge;
