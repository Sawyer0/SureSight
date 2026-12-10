-- Provision SureSight's database schemas and least-privilege roles.
-- Run as a database administrator against the target database before
-- migrations or services start. Set role passwords through the deployment's
-- secret manager after this script; this file contains no credentials.

DO $bootstrap$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'suresight_migrator') THEN
        CREATE ROLE suresight_migrator LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'suresight_rw') THEN
        CREATE ROLE suresight_rw LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'suresight_ro') THEN
        CREATE ROLE suresight_ro LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'langgraph_rw') THEN
        CREATE ROLE langgraph_rw LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'langgraph_ro') THEN
        CREATE ROLE langgraph_ro LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'suresight_account_purge') THEN
        CREATE ROLE suresight_account_purge LOGIN;
    END IF;
END
$bootstrap$;

CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION suresight_migrator;
CREATE SCHEMA IF NOT EXISTS langgraph AUTHORIZATION langgraph_rw;

GRANT USAGE, CREATE ON SCHEMA app TO suresight_migrator;
GRANT USAGE ON SCHEMA app TO suresight_rw, suresight_ro, suresight_account_purge;
GRANT USAGE, CREATE ON SCHEMA langgraph TO langgraph_rw;
GRANT USAGE ON SCHEMA langgraph TO langgraph_ro;
REVOKE ALL ON SCHEMA app FROM langgraph_ro;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO suresight_rw;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO suresight_rw;
GRANT SELECT ON ALL TABLES IN SCHEMA app TO suresight_ro;

ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO suresight_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app
    GRANT USAGE, SELECT ON SEQUENCES TO suresight_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app
    GRANT SELECT ON TABLES TO suresight_ro;

ALTER ROLE suresight_migrator SET search_path = app, pg_catalog;
ALTER ROLE suresight_rw SET search_path = app, pg_catalog;
ALTER ROLE suresight_ro SET search_path = app, pg_catalog;
ALTER ROLE suresight_account_purge SET search_path = app, pg_catalog;
ALTER ROLE langgraph_rw SET search_path = langgraph, pg_catalog;
ALTER ROLE langgraph_ro SET search_path = langgraph, pg_catalog;

GRANT SELECT ON ALL TABLES IN SCHEMA langgraph TO langgraph_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE langgraph_rw IN SCHEMA langgraph
    GRANT SELECT ON TABLES TO langgraph_ro;

REVOKE ALL ON SCHEMA langgraph FROM PUBLIC;
REVOKE ALL ON SCHEMA app FROM PUBLIC;

-- The account-purge role receives no table or sequence grants. The migration
-- grants it EXECUTE on app.purge_home_account(UUID, UUID) after creating that
-- SECURITY DEFINER function.
