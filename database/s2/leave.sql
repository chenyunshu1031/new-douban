SET LOCAL SESSION AUTHORIZATION DEFAULT;
\if :initial_setup
    REVOKE pj2_owner,pj2_guard FROM pj2_migrate;
    REVOKE CREATE ON DATABASE new_douban_test FROM pj2_owner;
\endif
DO $closed$
BEGIN
    IF current_user<>'postgres' OR session_user<>current_user OR current_database()<>'new_douban_test'
       OR pg_has_role('pj2_migrate','pj2_owner','MEMBER') OR pg_has_role('pj2_migrate','pj2_guard','MEMBER')
       OR has_database_privilege('pj2_owner',current_database(),'CREATE')
       OR has_schema_privilege('pj2_guard','pj2','CREATE')
       OR has_database_privilege('pj2_migrate',current_database(),'CONNECT,CREATE,TEMPORARY')
       OR EXISTS (SELECT FROM pg_roles WHERE shobj_description(oid,'pg_authid')='PJ2:S2:TEST:role:v1'
                  AND (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)) THEN
        RAISE EXCEPTION 'S2: unexpected retained authority';
    END IF;
END;
$closed$;
