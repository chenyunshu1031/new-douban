-- Include object identifiers: a rebuild with the same names must not pass as a no-op.
WITH objects AS (
  SELECT 'relation' AS kind, c.oid, ROW(c.relname,c.relkind,c.relowner,c.relacl,c.reloptions,
         CASE WHEN c.relkind='v' THEN pg_get_viewdef(c.oid) END,
         CASE WHEN c.relkind='i' THEN pg_get_indexdef(c.oid) END)::text AS definition
  FROM pg_class c WHERE c.relnamespace='pj2'::regnamespace
  UNION ALL
  SELECT 'function',p.oid,ROW(pg_get_functiondef(p.oid),p.proowner,p.proacl)::text
  FROM pg_proc p WHERE p.pronamespace='pj2'::regnamespace
  UNION ALL
  SELECT 'constraint',c.oid,pg_get_constraintdef(c.oid) FROM pg_constraint c WHERE c.connamespace='pj2'::regnamespace
  UNION ALL
  SELECT 'trigger',t.oid,pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON t.tgrelid=c.oid
  WHERE c.relnamespace='pj2'::regnamespace AND NOT t.tgisinternal
  UNION ALL
  SELECT 'columns',c.oid,string_agg(ROW(a.attname,a.atttypid,a.attnotnull,a.attidentity,a.attgenerated,
         a.attacl,pg_get_expr(d.adbin,d.adrelid))::text,'|' ORDER BY a.attnum)
  FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
  LEFT JOIN pg_attrdef d ON a.attrelid=d.adrelid AND a.attnum=d.adnum
  WHERE c.relnamespace='pj2'::regnamespace AND c.relkind='r' GROUP BY c.oid
)
SELECT md5(string_agg(ROW(kind,oid,definition)::text,'|' ORDER BY kind,oid)) AS object_digest
FROM objects \gset
