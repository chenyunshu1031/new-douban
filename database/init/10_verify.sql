-- Deliberately read only on a rerun. Do not repair a different release in place.
DO $verify$
DECLARE
    ns oid := to_regnamespace('pj2');
    tables text[] := ARRAY[
        'works','movie_details','book_details','music_details','creators','work_credits',
        'tags','work_tags','users','sessions','ratings','reviews','review_likes',
        'user_work_status','collections','collection_items','follows','sources',
        'source_records','import_batches','record_observations','source_rating_snapshots',
        'source_reviews','review_observations'];
    public_views text[] := ARRAY['v_catalog','v_stats','v_reference','v_external_reviews',
                                'v_reviews','v_work_tags','v_collections','v_people'];
    app_api text[] := ARRAY['me','my_records','my_network','my_feed','interact','set_status',
                            'create_collection','delete_collection','collection_item','set_follow'];
    auth_api text[] := ARRAY['register_account','login_lookup','issue_session','logout'];
    functions text[] := app_api || auth_api || ARRAY['import_work','visibility','actor','new_draft',
        'guard_like','guard_session','disable_sessions','check_ingest','keep_authorship','lifecycle'];
    role_name text;
    expected_api text[];
    expected_views text[];
    collection_table oid := (SELECT oid FROM pg_class WHERE relnamespace=ns AND relname='collections');
BEGIN
    -- Accept exactly the original core, or the complete two-function S7 extension.
    -- A partial install, an overload or an unrelated function must still fail closed.
    IF EXISTS (SELECT FROM pg_proc WHERE pronamespace=ns AND proname IN ('edit_collection','my_likes')) THEN
        IF NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace=ns AND proname='edit_collection'
                       AND oidvectortypes(proargtypes)='bytea, bigint, text, text'
                       AND prorettype='void'::regtype AND NOT proretset)
           OR NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace=ns AND proname='my_likes'
                          AND oidvectortypes(proargtypes)='bytea, bigint[]'
                          AND prorettype='bigint'::regtype AND proretset)
           OR NOT has_column_privilege('pj2_guard',collection_table,'description','UPDATE') THEN
            RAISE EXCEPTION 'Incomplete S7 installation';
        END IF;
        app_api := app_api || ARRAY['edit_collection','my_likes'];
        functions := functions || ARRAY['edit_collection','my_likes'];
    ELSIF has_column_privilege('pj2_guard',collection_table,'description','UPDATE') THEN
        RAISE EXCEPTION 'Unexpected grant without the S7 installation';
    END IF;
    IF ns IS NULL OR obj_description(ns,'pg_namespace') IS DISTINCT FROM 'PJ2:24:R2:1'
       OR (SELECT nspowner FROM pg_namespace WHERE oid=ns) <> 'pj2_owner'::regrole
       OR EXISTS (SELECT FROM pg_class WHERE relnamespace=ns AND relowner <> 'pj2_owner'::regrole)
       OR (SELECT count(*) FROM pg_class WHERE relnamespace=ns AND relkind IN ('r','p'))<>24
       OR (SELECT count(*) FROM pg_class WHERE relnamespace=ns AND relkind='r'
           AND relname::text=ANY(tables))<>24
       OR (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
           WHERE c.relnamespace=ns AND NOT t.tgisinternal AND t.tgenabled='O')<>13
       OR (SELECT count(*) FROM pg_class WHERE relnamespace=ns AND relkind='v'
           AND reloptions @> ARRAY['security_barrier=true'])<>9 THEN
        RAISE EXCEPTION 'Unexpected PJ2 version, ownership or object set';
    END IF;
    IF (SELECT count(*) FROM pg_proc WHERE pronamespace=ns)<>cardinality(functions)
       OR (SELECT count(DISTINCT proname) FROM pg_proc WHERE pronamespace=ns
           AND proname::text=ANY(functions))<>cardinality(functions)
       OR EXISTS (
           SELECT FROM pg_proc p WHERE pronamespace=ns AND (
               prosecdef IS DISTINCT FROM (proname NOT IN ('keep_authorship','lifecycle'))
               OR proowner <> CASE WHEN prosecdef THEN 'pj2_guard'::regrole ELSE 'pj2_owner'::regrole END
               OR NOT EXISTS (SELECT FROM unnest(p.proconfig) v(setting)
                              WHERE replace(v.setting,' ','')='search_path=pg_catalog,pg_temp')
               OR EXISTS (SELECT FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                          WHERE a.grantee=0)))
       OR has_schema_privilege('public',ns,'USAGE,CREATE')
       OR has_schema_privilege('pj2_guard',ns,'CREATE') THEN
        RAISE EXCEPTION 'Unexpected function owner, path, visibility or lingering CREATE';
    END IF;

    FOREACH role_name IN ARRAY ARRAY['pj2_app','pj2_auth_writer','pj2_ingest','pj2_admin'] LOOP
        expected_api := CASE role_name WHEN 'pj2_app' THEN app_api WHEN 'pj2_auth_writer' THEN auth_api
                           WHEN 'pj2_ingest' THEN ARRAY['import_work'] ELSE ARRAY['visibility'] END;
        expected_views := CASE WHEN role_name='pj2_app' THEN public_views
                           WHEN role_name='pj2_auth_writer' THEN ARRAY[]::text[]
                           ELSE ARRAY['v_import_receipts'] END;
        IF NOT has_schema_privilege(role_name::name,ns,'USAGE')
           OR has_schema_privilege(role_name::name,ns,'CREATE')
           OR EXISTS (SELECT FROM pg_proc p WHERE p.pronamespace=ns AND
                      has_function_privilege(role_name::name,p.oid,'EXECUTE')
                          IS DISTINCT FROM (p.proname::text=ANY(expected_api)))
           OR (SELECT count(*) FROM pg_class WHERE relnamespace=ns AND relkind='v'
               AND relname::text=ANY(expected_views))<>cardinality(expected_views)
           OR EXISTS (SELECT FROM pg_class c WHERE c.relnamespace=ns AND c.relkind='v'
                      AND has_table_privilege(role_name::name,c.oid,'SELECT')
                          IS DISTINCT FROM (c.relname::text=ANY(expected_views)))
           OR EXISTS (SELECT FROM pg_class c WHERE c.relnamespace=ns AND c.relkind IN ('r','v')
                      AND (has_table_privilege(role_name::name,c.oid,'DELETE,TRUNCATE,TRIGGER')
                           OR has_any_column_privilege(role_name::name,c.oid,'REFERENCES')
                           OR ((role_name<>'pj2_admin' OR c.relname<>'sources') AND
                               has_any_column_privilege(role_name::name,c.oid,'INSERT'))
                           OR ((role_name<>'pj2_admin' OR c.relname NOT IN ('sources','works','users','import_batches')) AND
                               has_any_column_privilege(role_name::name,c.oid,'UPDATE'))
                           OR (c.relkind='v' AND c.relname::text<>ALL(expected_views) AND
                               has_any_column_privilege(role_name::name,c.oid,'SELECT'))
                           OR (c.relkind='r' AND (role_name<>'pj2_admin'
                               OR c.relname NOT IN ('sources','works','users','import_batches','source_reviews')) AND
                               has_any_column_privilege(role_name::name,c.oid,'SELECT'))))
           -- PostgreSQL may reorder AND terms. This function rejects every non-sequence OID.
           OR EXISTS (SELECT FROM pg_class c WHERE CASE
                      WHEN c.relnamespace=ns AND c.relkind='S'
                      THEN has_sequence_privilege(role_name::name,c.oid,'USAGE,SELECT,UPDATE')
                      ELSE false END) THEN
            RAISE EXCEPTION 'Unexpected grants for %',role_name;
        END IF;
    END LOOP;
    IF has_column_privilege('pj2_admin',(SELECT oid FROM pg_class WHERE relnamespace=ns AND relname='users'),
                            'password_hash','SELECT')
       OR has_any_column_privilege('pj2_admin',(SELECT oid FROM pg_class WHERE relnamespace=ns AND relname='sessions'),
                                   'SELECT,INSERT,UPDATE') THEN
        RAISE EXCEPTION 'Admin access to credentials must remain closed';
    END IF;
END;
$verify$;
