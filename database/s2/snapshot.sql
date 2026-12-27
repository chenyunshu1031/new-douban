-- The digests remain psql variables. No role names, passwords, other database names or data in output.
SELECT (SELECT md5(string_agg(ROW(oid,rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,
                                 rolcanlogin,rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil,rolconfig)::text,
                                  '|' ORDER BY oid)) FROM pg_roles
        WHERE rolname NOT IN ('pj2_owner','pj2_guard','pj2_migrate','pj2_app',
                              'pj2_auth_writer','pj2_ingest','pj2_admin')) AS roles_digest,
       (SELECT md5(string_agg(ROW(oid,datname,datdba,encoding,datcollate,datctype,datistemplate,
                                  datallowconn,datconnlimit,dattablespace,datacl)::text,'|' ORDER BY oid))
        FROM pg_database WHERE datname<>'new_douban_test') AS dbs_digest,
       (SELECT md5(coalesce(string_agg(ROW(roleid,member,grantor,admin_option)::text,
                                          '|' ORDER BY roleid,member),'')) FROM pg_auth_members) AS membership_digest,
       (SELECT md5(system_identifier::text) FROM pg_control_system()) AS instance_digest \gset
