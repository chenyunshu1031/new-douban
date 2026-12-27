-- Only called after BEGIN in schema.sql. Check role, target, endpoint and independent database marker.
DO $scope$
DECLARE
    names text[] := ARRAY['pj2_owner','pj2_guard','pj2_migrate','pj2_app',
                          'pj2_auth_writer','pj2_ingest','pj2_admin'];
BEGIN
    IF current_database()<>'new_douban_test' OR current_user<>'postgres' OR session_user<>current_user
       OR NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
       OR inet_server_addr() IS DISTINCT FROM inet '127.0.0.1' OR inet_server_port() IS DISTINCT FROM 5432
       OR current_setting('server_version_num')::int<>140024 OR pg_is_in_recovery()
       OR lower(replace(current_setting('data_directory'),chr(92),'/'))<>'d:/postgresql/14/data'
       OR NOT EXISTS (SELECT FROM pg_database WHERE datname=current_database() AND datdba='postgres'::regrole
                      AND shobj_description(oid,'pg_database')='PJ2:S2:TEST:v1'
                      AND NOT has_database_privilege('public',oid,'CREATE,CONNECT,TEMPORARY')) THEN
        RAISE EXCEPTION 'S2: refusing unapproved target or administrator';
    END IF;
    PERFORM pg_advisory_xact_lock(117966,24);
    IF to_regnamespace('pj2') IS NULL THEN
        IF EXISTS (SELECT FROM pg_roles WHERE rolname::text=ANY(names)) THEN
            RAISE EXCEPTION 'S2: role name collision, no existing account will be changed';
        END IF;
    ELSIF obj_description(to_regnamespace('pj2'),'pg_namespace') IS DISTINCT FROM 'PJ2:24:R2:1'
       OR (SELECT count(*) FROM pg_roles WHERE rolname::text=ANY(names) AND NOT rolcanlogin
           AND shobj_description(oid,'pg_authid')='PJ2:S2:TEST:role:v1')<>7 THEN
        RAISE EXCEPTION 'S2: unknown schema or roles, refusing to modify';
    END IF;
END;
$scope$;

SELECT to_regnamespace('pj2') IS NULL AS initial_setup \gset
\if :initial_setup
    \echo PJ2_S2_SCHEMA_AND_SEVEN_ROLE_NAMES_FREE
    -- NOLOGIN prevents project roles from authenticating to databases with default PUBLIC CONNECT.
    DO $roles$
    DECLARE r text;
    BEGIN
        FOREACH r IN ARRAY ARRAY['pj2_owner','pj2_guard','pj2_migrate','pj2_app',
                                  'pj2_auth_writer','pj2_ingest','pj2_admin'] LOOP
            EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', r);
            EXECUTE format('COMMENT ON ROLE %I IS %L', r, 'PJ2:S2:TEST:role:v1');
        END LOOP;
    END;
    $roles$;
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;
    GRANT CONNECT ON DATABASE new_douban_test TO pj2_app,pj2_auth_writer,pj2_ingest,pj2_admin;
    GRANT CREATE ON DATABASE new_douban_test TO pj2_owner;
    GRANT pj2_owner,pj2_guard TO pj2_migrate;
\endif
SET LOCAL SESSION AUTHORIZATION pj2_migrate;
