-- PostgreSQL 14 / psql -X. The S2 wrapper grants temporary membership inside this transaction only.
\set ON_ERROR_STOP on
\encoding UTF8
BEGIN;
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
\if :{?pj2_s2_scoped}
    \ir s2/enter.sql
\endif

DO $target$
DECLARE
    expected text := CASE current_database()
        WHEN 'new_douban_test' THEN 'PJ2:S2:TEST:v1'
        WHEN 'new_douban' THEN 'PJ2:S2:DEMO:v1'
        WHEN 'new_douban_bench' THEN 'PJ2:S2:BENCH:v1'
    END;
    roles text[] := ARRAY['pj2_owner','pj2_guard','pj2_migrate','pj2_app',
                          'pj2_auth_writer','pj2_ingest','pj2_admin'];
    dbid oid := (SELECT oid FROM pg_database WHERE datname=current_database());
BEGIN
    IF expected IS NULL OR shobj_description(dbid,'pg_database') IS DISTINCT FROM expected
       OR inet_server_addr() IS DISTINCT FROM inet '127.0.0.1'
       OR inet_server_port() IS DISTINCT FROM 5432
       OR current_setting('server_version_num')::int NOT BETWEEN 140000 AND 149999
       OR current_setting('server_encoding') <> 'UTF8'
       OR session_user <> 'pj2_migrate' OR current_user <> session_user THEN
        RAISE EXCEPTION 'Refusing unapproved instance, database, marker or migration identity';
    END IF;

    -- The marker must be controlled by a separate administrator.
    IF EXISTS (SELECT FROM pg_database WHERE oid=dbid AND pg_get_userbyid(datdba)::text=ANY(roles))
       OR (SELECT count(*) FROM pg_roles WHERE rolname::text=ANY(roles)) <> cardinality(roles)
       OR EXISTS (SELECT FROM pg_roles r WHERE r.rolname::text=ANY(roles)
          AND (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls
               OR (r.rolname IN ('pj2_owner','pj2_guard') AND (r.rolcanlogin OR r.rolinherit))
               OR (r.rolname='pj2_migrate' AND r.rolinherit)
               OR (r.rolname IN ('pj2_app','pj2_auth_writer','pj2_ingest','pj2_admin')
                   AND ((current_database()<>'new_douban_test' AND NOT r.rolcanlogin)
                        OR NOT has_database_privilege(r.oid,dbid,'CONNECT')))
               OR (r.rolname<>'pj2_owner' AND has_database_privilege(r.oid,dbid,'CREATE'))
               OR EXISTS (SELECT FROM pg_namespace n WHERE n.nspname='public'
                          AND has_schema_privilege(r.oid,n.oid,'CREATE')))) THEN
        RAISE EXCEPTION 'Unsafe roles or database defaults. Check dedicated database preparation.';
    END IF;
    IF EXISTS (
        SELECT FROM pg_auth_members m
        JOIN pg_roles member_role ON member_role.oid=m.member
        JOIN pg_roles group_role ON group_role.oid=m.roleid
        WHERE (member_role.rolname::text=ANY(roles) OR group_role.rolname::text=ANY(roles))
          AND NOT (member_role.rolname='pj2_migrate' AND NOT m.admin_option
                   AND group_role.rolname IN ('pj2_owner','pj2_guard'))
    ) THEN
        RAISE EXCEPTION 'Unexpected project role membership';
    END IF;
END;
$target$;

-- Serialize initialization in this database; recheck after obtaining the lock.
SELECT pg_advisory_xact_lock(117966, 24);
SELECT to_regnamespace('pj2') IS NULL AS fresh \gset
\if :fresh
    DO $empty$
    BEGIN
        IF NOT pg_has_role(session_user,'pj2_owner','MEMBER')
           OR NOT pg_has_role(session_user,'pj2_guard','MEMBER')
           OR NOT has_database_privilege('pj2_owner',current_database(),'CREATE')
           OR EXISTS (SELECT FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname NOT IN ('information_schema','public'))
           OR EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
           OR EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace)
           OR EXISTS (SELECT FROM pg_default_acl WHERE defaclrole IN ('pj2_owner'::regrole,'pj2_guard'::regrole)) THEN
            RAISE EXCEPTION 'Expected a clean, dedicated database and temporary migration memberships';
        END IF;
    END;
    $empty$;

    SET LOCAL ROLE pj2_owner;
    ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
    CREATE SCHEMA pj2;
    REVOKE ALL ON SCHEMA pj2 FROM PUBLIC;
    GRANT USAGE, CREATE ON SCHEMA pj2 TO pj2_guard;
    SET LOCAL ROLE pj2_guard;
    ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

    SET LOCAL ROLE pj2_owner;
    \ir init/01_tables.sql
    \ir init/01b_title.sql
    \ir init/02_internal.sql
    \ir init/03_triggers.sql
    \ir init/04_statistics.sql
    \ir init/05_public.sql
    SET LOCAL ROLE pj2_guard;
    \ir init/06_sessions.sql
    \ir init/07_community.sql
    \ir init/07b_social.sql
    \ir init/08_import.sql
    \ir init/09_access.sql
    SET LOCAL ROLE pj2_owner;
    REVOKE CREATE ON SCHEMA pj2 FROM pj2_guard;
    COMMENT ON SCHEMA pj2 IS 'PJ2:24:R2:1';
    SET LOCAL ROLE NONE;
\else
    \echo 'Existing pj2 schema: verify the installed release only; never overwrite it.'
\endif
\ir init/10_verify.sql
\if :{?pj2_s2_scoped}
    \ir s2/leave.sql
\endif
COMMIT;
\echo 'PJ2:24:R2:1 verified.'
