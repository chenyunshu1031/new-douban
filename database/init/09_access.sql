-- pj2_guard issues EXECUTE only on these exact signatures. Helpers remain private.
GRANT EXECUTE ON FUNCTION
    pj2.me(bytea), pj2.my_records(bytea), pj2.my_network(bytea), pj2.my_feed(bytea,integer),
    pj2.interact(bytea,text,bigint,text), pj2.set_status(bytea,bigint,text),
    pj2.create_collection(bytea,text,text), pj2.delete_collection(bytea,bigint),
    pj2.collection_item(bytea,bigint,bigint,text,text), pj2.set_follow(bytea,bigint,boolean)
    TO pj2_app;
GRANT EXECUTE ON FUNCTION
    pj2.register_account(text,text,text), pj2.login_lookup(text),
    pj2.issue_session(bigint,bytea,timestamptz), pj2.logout(bytea,boolean)
    TO pj2_auth_writer;
GRANT EXECUTE ON FUNCTION pj2.import_work(text,text,timestamptz,jsonb) TO pj2_ingest;
GRANT EXECUTE ON FUNCTION pj2.visibility(bigint,text,boolean) TO pj2_admin;

SET LOCAL ROLE pj2_owner;
GRANT USAGE ON SCHEMA pj2 TO pj2_app,pj2_auth_writer,pj2_ingest,pj2_admin;
GRANT SELECT ON pj2.v_catalog,pj2.v_stats,pj2.v_reference,pj2.v_external_reviews,
                pj2.v_reviews,pj2.v_work_tags,pj2.v_collections,pj2.v_people TO pj2_app;
GRANT SELECT ON pj2.v_import_receipts TO pj2_ingest,pj2_admin;

-- Administration is a separate human-controlled connection. New sources start closed.
GRANT SELECT(source_id,source_code,permitted,policy_ref), INSERT(source_code,policy_ref),
      UPDATE(policy_ref,permitted) ON pj2.sources TO pj2_admin;
GRANT SELECT(batch_id,batch_key,state), UPDATE(state) ON pj2.import_batches TO pj2_admin;
GRANT SELECT(work_id,state,title,work_type), UPDATE(state) ON pj2.works TO pj2_admin;
GRANT SELECT(record_id,comment_key,visible) ON pj2.source_reviews TO pj2_admin;
GRANT SELECT(user_id,enabled), UPDATE(enabled) ON pj2.users TO pj2_admin;
