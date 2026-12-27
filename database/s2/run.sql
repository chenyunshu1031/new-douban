-- Run from a new postgres maintenance connection with PostgreSQL 14 psql -X.
\set ON_ERROR_STOP on
\encoding UTF8
\pset pager off
\set VERBOSITY default
SET search_path=pg_catalog,pg_temp;
SET lock_timeout='5s';
SET statement_timeout='60s';
DO $before$
BEGIN
    IF current_database()<>'postgres' OR current_user<>'postgres' OR session_user<>current_user
       OR NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
       OR inet_server_addr() IS DISTINCT FROM inet '127.0.0.1'
       OR inet_server_port() IS DISTINCT FROM 5432 OR pg_is_in_recovery()
       OR current_setting('server_version_num')::int<>140024
       OR lower(replace(current_setting('data_directory'),chr(92),'/'))<>'d:/postgresql/14/data' THEN
        RAISE EXCEPTION 'S2: unexpected maintenance connection, instance or version';
    END IF;
    IF NOT pg_try_advisory_lock(117966,140024) THEN
        RAISE EXCEPTION 'S2: another preparation session is running';
    END IF;
    IF EXISTS (SELECT FROM pg_database WHERE datname='new_douban_test') THEN
        IF NOT EXISTS (SELECT FROM pg_database WHERE datname='new_douban_test'
              AND datdba='postgres'::regrole AND shobj_description(oid,'pg_database')='PJ2:S2:TEST:v1') THEN
            RAISE EXCEPTION 'S2: existing target is not a marked PJ2 test database';
        END IF;
    ELSIF EXISTS (SELECT FROM pg_roles WHERE rolname IN ('pj2_owner','pj2_guard','pj2_migrate',
                       'pj2_app','pj2_auth_writer','pj2_ingest','pj2_admin')) THEN
        RAISE EXCEPTION 'S2: a project role name already exists. Nothing will be reused';
    END IF;
END;
$before$;

-- Compare non-project catalog metadata only. Do not visit any other course database.
\ir snapshot.sql
\set old_roles :roles_digest
\set old_dbs :dbs_digest
\set old_memberships :membership_digest
\set old_instance :instance_digest
SELECT NOT EXISTS(SELECT FROM pg_database WHERE datname='new_douban_test') AS create_new \gset
\if :create_new
    \echo PJ2_S2_PREFLIGHT_OK_NEW
    -- Separate command: CREATE DATABASE cannot run in a transaction.
    CREATE DATABASE new_douban_test WITH OWNER postgres TEMPLATE template0 ENCODING 'UTF8' CONNECTION LIMIT 0;
    BEGIN;
    REVOKE ALL ON DATABASE new_douban_test FROM PUBLIC;
    COMMENT ON DATABASE new_douban_test IS 'PJ2:S2:TEST:v1';
    ALTER DATABASE new_douban_test CONNECTION LIMIT -1;
    COMMIT;
    \echo PJ2_S2_CREATED_AND_MARKED
\else
    \echo PJ2_S2_EXISTING_MARKED_TARGET
\endif
SELECT oid::text AS expected_db FROM pg_database WHERE datname='new_douban_test' \gset
\connect new_douban_test
SET search_path=pg_catalog,pg_temp;
SET statement_timeout='60s';
SET lock_timeout='5s';
\ir snapshot.sql
SELECT :'instance_digest'=:'old_instance'
       AND (SELECT oid FROM pg_database WHERE datname=current_database())=:'expected_db'::oid
       AS same_instance \gset
\if :same_instance
    \echo PJ2_S2_SERVER_AND_DATABASE_MATCH
\else
    DO $$ BEGIN RAISE EXCEPTION 'S2: instance or database changed'; END $$;
\endif

\set pj2_s2_scoped true
\ir ../schema.sql
\ir fingerprint.sql
\set first_fingerprint :object_digest
\echo PJ2_S2_REPEAT_START
\ir ../schema.sql
\ir fingerprint.sql
SELECT :'first_fingerprint'=:'object_digest' AS unchanged \gset
\if :unchanged
    \echo PJ2_S2_REPEAT_VERIFIED
\else
    DO $$ BEGIN RAISE EXCEPTION 'S2: schema changed during repeat'; END $$;
\endif
\ir verify.sql
\ir snapshot.sql
SELECT :'old_roles'=:'roles_digest' AND :'old_dbs'=:'dbs_digest'
       AND :'old_memberships'=:'membership_digest' AS other_objects_unchanged \gset
\if :other_objects_unchanged
    \echo PJ2_S2_OTHER_DATABASES_AND_ROLES_UNCHANGED
\else
    DO $$ BEGIN RAISE EXCEPTION 'S2: concurrent change to unrelated catalog metadata, review it'; END $$;
\endif
\echo PJ2_S2_OK
