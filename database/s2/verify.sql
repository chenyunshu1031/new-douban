-- S2 only: every test write uses a negative fixture key on the empty marked database.
-- Do not run on imported data. The final ROLLBACK also restores all effective identities.
\set ON_ERROR_STOP on
\encoding UTF8
SET search_path=pg_catalog,pg_temp;
BEGIN;
SET LOCAL search_path=pg_catalog,pg_temp;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='20s';
DO $check$
DECLARE t name; populated boolean; counts int[];
BEGIN
    IF current_database()<>'new_douban_test' OR current_user<>'postgres' OR session_user<>current_user
       OR inet_server_addr() IS DISTINCT FROM inet '127.0.0.1' OR inet_server_port() IS DISTINCT FROM 5432
       OR current_setting('server_version_num')::int<>140024 OR pg_is_in_recovery()
       OR lower(replace(current_setting('data_directory'),chr(92),'/'))<>'d:/postgresql/14/data'
       OR NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
       OR NOT EXISTS (SELECT FROM pg_database WHERE datname=current_database() AND datdba='postgres'::regrole
           AND shobj_description(oid,'pg_database')='PJ2:S2:TEST:v1')
       OR obj_description('pj2'::regnamespace,'pg_namespace') IS DISTINCT FROM 'PJ2:24:R2:1' THEN
        RAISE EXCEPTION 'S2 fixture target mismatch';
    END IF;
    SELECT ARRAY[count(*) FILTER(WHERE contype='p'),count(*) FILTER(WHERE contype='u'),
                 count(*) FILTER(WHERE contype='f'),count(*) FILTER(WHERE contype='c')]
    INTO counts FROM pg_constraint WHERE connamespace='pj2'::regnamespace;
    IF counts<>ARRAY[24,9,32,64] OR EXISTS (SELECT FROM pg_constraint WHERE connamespace='pj2'::regnamespace AND NOT convalidated)
       OR (SELECT count(*) FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
          WHERE c.relnamespace='pj2'::regnamespace AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped)<>109
       OR (SELECT count(*) FROM pg_class WHERE relnamespace='pj2'::regnamespace AND relkind='S')<>11
       OR (SELECT count(*) FROM pg_class WHERE relnamespace='pj2'::regnamespace AND relkind='i'
           AND oid IN (SELECT indexrelid FROM pg_index WHERE indisvalid AND indisready))<>46 THEN
        RAISE EXCEPTION 'S2 model counts mismatch: %',counts;
    END IF;
    FOR t IN SELECT relname FROM pg_class WHERE relnamespace='pj2'::regnamespace AND relkind='r' LOOP
        EXECUTE format('SELECT EXISTS (SELECT FROM pj2.%I)',t) INTO populated;
        IF populated THEN RAISE EXCEPTION 'S2: fixture tests restricted to an empty project'; END IF;
    END LOOP;
END;
$check$;
SELECT current_database() AS db,current_setting('server_version') AS pg_version,
       count(*) FILTER (WHERE relkind='r') AS tables,
       (SELECT count(*) FROM pg_attribute a JOIN pg_class r ON r.oid=a.attrelid
         WHERE r.relnamespace='pj2'::regnamespace AND r.relkind='r' AND a.attnum>0 AND NOT a.attisdropped) AS columns,
       count(*) FILTER (WHERE relkind='S') AS sequences,count(*) FILTER (WHERE relkind='i') AS indexes,
       count(*) FILTER (WHERE relkind='v') AS views,
       (SELECT count(*) FROM pg_proc WHERE pronamespace='pj2'::regnamespace) AS functions,
       (SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgrelid IN
            (SELECT oid FROM pg_class WHERE relnamespace='pj2'::regnamespace)) AS triggers
FROM pg_class WHERE relnamespace='pj2'::regnamespace;
SELECT contype,count(*) AS constraints FROM pg_constraint WHERE connamespace='pj2'::regnamespace
GROUP BY contype ORDER BY contype;
\echo PJ2_S2_MODEL_OK

-- nextval() in earlier, rolled-back imports can leave gaps. Detect only changes made here.
SELECT jsonb_object_agg(sequencename,last_value)::text AS s2_sequence_before
FROM pg_sequences WHERE schemaname='pj2' \gset

SET LOCAL SESSION AUTHORIZATION pj2_owner;
INSERT INTO pj2.works(work_id,work_type,title,release_value,synopsis)
    OVERRIDING SYSTEM VALUE VALUES(-11,'movie','S2 fixture','2026','rollback only');
INSERT INTO pj2.users(user_id,username_key,nickname,password_hash) OVERRIDING SYSTEM VALUE
    VALUES(-11,'s2_actor','test A','$argon2id$fixture'),(-12,'s2_other','test B','$argon2id$fixture');
INSERT INTO pj2.sessions(session_id,user_id,token_digest,expires_at) OVERRIDING SYSTEM VALUE
    VALUES(-11,-11,sha256(convert_to('S2 dummy','UTF8')),now()+interval '2 minutes');
DO $model$
DECLARE invalid_stars numeric; failed_constraint text;
BEGIN
    BEGIN
        UPDATE pj2.works SET state='active' WHERE work_id=-11;
        SET CONSTRAINTS ALL IMMEDIATE;
        RAISE EXCEPTION 'Expected missing subtype rejection';
    EXCEPTION WHEN foreign_key_violation THEN
        GET STACKED DIAGNOSTICS failed_constraint = CONSTRAINT_NAME;
        IF failed_constraint <> 'fk_works_movie' THEN RAISE; END IF;
        RAISE NOTICE 'missing detail % %', SQLSTATE, failed_constraint;
    END;
    BEGIN
        INSERT INTO pj2.book_details(work_id) VALUES(-11);
        RAISE EXCEPTION 'Expected subtype mismatch rejection';
    EXCEPTION WHEN foreign_key_violation THEN
        GET STACKED DIAGNOSTICS failed_constraint = CONSTRAINT_NAME;
        IF failed_constraint <> 'fk_book_details_typed' THEN RAISE; END IF;
        RAISE NOTICE 'wrong detail type % %', SQLSTATE, failed_constraint;
    END;
    BEGIN
        INSERT INTO pj2.tags(tag_id,tag_key) OVERRIDING SYSTEM VALUE VALUES(-11,NULL);
        RAISE EXCEPTION 'Expected NOT NULL rejection';
    EXCEPTION WHEN not_null_violation THEN RAISE NOTICE 'tags.tag_key NULL %', SQLSTATE; END;
    FOREACH invalid_stars IN ARRAY ARRAY[0,2.5,6] LOOP
        BEGIN
            INSERT INTO pj2.ratings(rating_id,user_id,work_id,stars) OVERRIDING SYSTEM VALUE
                VALUES(-11,-11,-11,invalid_stars);
            RAISE EXCEPTION 'Expected invalid rating rejection';
        EXCEPTION WHEN check_violation THEN
            GET STACKED DIAGNOSTICS failed_constraint = CONSTRAINT_NAME;
            IF failed_constraint <> 'ck_ratings_stars' THEN RAISE; END IF;
            RAISE NOTICE 'invalid stars %: % %', invalid_stars, SQLSTATE, failed_constraint;
        END;
    END LOOP;
END;
$model$;
INSERT INTO pj2.movie_details(work_id,runtime_min) VALUES(-11,98);
UPDATE pj2.works SET state='active' WHERE work_id=-11;
SET CONSTRAINTS ALL IMMEDIATE;
INSERT INTO pj2.ratings(rating_id,user_id,work_id,stars) OVERRIDING SYSTEM VALUE VALUES(-11,-11,-11,5);
INSERT INTO pj2.collections(collection_id,owner_id,name,description) OVERRIDING SYSTEM VALUE VALUES(-12,-12,'S2','rollback only');
DO $duplicate$
DECLARE failed_constraint text;
BEGIN
    INSERT INTO pj2.ratings(rating_id,user_id,work_id,stars) OVERRIDING SYSTEM VALUE VALUES(-12,-11,-11,4);
    RAISE EXCEPTION 'Duplicate rating succeeded';
EXCEPTION WHEN unique_violation THEN
    GET STACKED DIAGNOSTICS failed_constraint = CONSTRAINT_NAME;
    IF failed_constraint <> 'uq_ratings' THEN RAISE; END IF;
    RAISE NOTICE 'duplicate rating % %', SQLSTATE, failed_constraint;
END;
$duplicate$;
\echo PJ2_S2_CONSTRAINTS_OK

SET LOCAL SESSION AUTHORIZATION pj2_app;
DO $app$
DECLARE d bytea := sha256(convert_to('S2 dummy','UTF8'));
BEGIN
    IF current_user<>'pj2_app' OR session_user<>current_user THEN RAISE EXCEPTION 'Unexpected identity'; END IF;
    IF NOT EXISTS(SELECT FROM pj2.v_catalog WHERE work_id=-11 AND votes=1 AND mean_score=5 AND s5=1)
       OR NOT EXISTS(SELECT FROM pj2.me(d) WHERE user_id=-11) THEN
        RAISE EXCEPTION 'Missing visible fixture or invalid identity';
    END IF;
    PERFORM pj2.set_status(d,-11,'want');
    PERFORM pj2.interact(d,'rerate',-11,'3');
    IF NOT EXISTS(SELECT FROM pj2.my_records(d) WHERE work_id=-11 AND status='want' AND stars=3)
       OR NOT EXISTS(SELECT FROM pj2.v_stats WHERE work_id=-11 AND votes=1 AND s3=1 AND s5=0 AND mean_score=3) THEN
        RAISE EXCEPTION 'Application role cannot apply permitted changes';
    END IF;
    BEGIN PERFORM password_hash FROM pj2.users LIMIT 1; RAISE EXCEPTION 'App saw user hashes';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN PERFORM 1 FROM pj2.sessions; RAISE EXCEPTION 'App saw sessions';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN UPDATE pj2.ratings SET stars=2 WHERE rating_id=-11; RAISE EXCEPTION 'Direct rating write succeeded';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN PERFORM pj2.actor(d,false); RAISE EXCEPTION 'Private helper callable';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN PERFORM pj2.collection_item(d,-12,-11,'add'); RAISE EXCEPTION 'Non-owner changed collection';
    EXCEPTION WHEN insufficient_privilege THEN
        IF SQLERRM<>'Not your collection' THEN RAISE; END IF;
    END;
END;
$app$;
\echo PJ2_S2_APP_ALLOWED_AND_DENIED_OK

SET LOCAL SESSION AUTHORIZATION pj2_auth_writer;
DO $auth$
BEGIN
    IF NOT EXISTS(SELECT FROM pj2.login_lookup('s2_actor') WHERE uid=-11) THEN RAISE EXCEPTION 'Lookup failed'; END IF;
    BEGIN PERFORM password_hash FROM pj2.users; RAISE EXCEPTION 'Auth read all hashes';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN UPDATE pj2.sessions SET revoked_at=now() WHERE false; RAISE EXCEPTION 'Auth updated sessions directly';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END;
$auth$;

SET LOCAL SESSION AUTHORIZATION pj2_ingest;
DO $ingest$
BEGIN
    PERFORM 1 FROM pj2.v_import_receipts;
    BEGIN PERFORM pj2.import_work('s2_closed','s2_probe',now(),'{"rating":{},"reviews":[]}'::jsonb);
        RAISE EXCEPTION 'Closed source accepted';
    EXCEPTION WHEN insufficient_privilege THEN
        IF SQLERRM<>'Unapproved source' THEN RAISE; END IF;
    END;
    BEGIN UPDATE pj2.works SET state='active' WHERE false; RAISE EXCEPTION 'Importer published';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN UPDATE pj2.sources SET permitted=true WHERE false; RAISE EXCEPTION 'Importer approved source';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END;
$ingest$;

SET LOCAL SESSION AUTHORIZATION pj2_admin;
DO $admin$
BEGIN
    PERFORM work_id,state FROM pj2.works;
    UPDATE pj2.sources SET permitted=false WHERE false;
    BEGIN PERFORM token_digest FROM pj2.sessions; RAISE EXCEPTION 'Admin saw session data';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN PERFORM password_hash FROM pj2.users; RAISE EXCEPTION 'Admin saw hashes';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END;
$admin$;
SET LOCAL SESSION AUTHORIZATION pj2_migrate;
DO $migrate$
BEGIN
    BEGIN PERFORM 1 FROM pj2.works LIMIT 1; RAISE EXCEPTION 'Retained migration access';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END;
$migrate$;
\echo PJ2_S2_AUTH_INGEST_ADMIN_MIGRATE_OK
ROLLBACK;

DO $cleanup$
DECLARE t name; populated boolean;
BEGIN
    IF session_user<>'postgres' OR current_user<>session_user OR current_database()<>'new_douban_test'
       OR pg_has_role('pj2_migrate','pj2_owner','MEMBER') OR pg_has_role('pj2_migrate','pj2_guard','MEMBER')
       OR has_database_privilege('pj2_owner',current_database(),'CREATE')
       OR has_schema_privilege('pj2_guard','pj2','CREATE')
       OR has_database_privilege('public',current_database(),'CONNECT,TEMP,CREATE') THEN
        RAISE EXCEPTION 'Residual privileges';
    END IF;
    FOR t IN SELECT relname FROM pg_class WHERE relnamespace='pj2'::regnamespace AND relkind='r' LOOP
        EXECUTE format('SELECT EXISTS (SELECT FROM pj2.%I)',t) INTO populated;
        IF populated THEN RAISE EXCEPTION 'Residual fixture rows'; END IF;
    END LOOP;
END;
$cleanup$;
SELECT jsonb_object_agg(sequencename,last_value) = :'s2_sequence_before'::jsonb
       AND count(*)=11 AS s2_sequences_unchanged
FROM pg_sequences WHERE schemaname='pj2' \gset
\if :s2_sequences_unchanged
    \echo PJ2_S2_IDENTITY_SEQUENCES_UNCHANGED
\else
    DO $$ BEGIN RAISE EXCEPTION 'S2 probe consumed identity values'; END $$;
\endif
SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,has_database_privilege(oid,current_database(),'CREATE') AS db_create,
       has_schema_privilege(oid,'pj2','CREATE') AS schema_create
FROM pg_roles WHERE shobj_description(oid,'pg_authid')='PJ2:S2:TEST:role:v1' ORDER BY rolname;
\echo PJ2_S2_ZERO_ROWS_TEMP_GRANTS_CLOSED
