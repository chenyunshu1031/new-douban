-- Psycopg 3 templates. Execute one labelled statement at a time, never as a migration.
-- Bind values with cursor.execute(sql, mapping). d is a server-derived bytea digest.
-- Q01 pj2_app: type, tag_id and pattern may be None. Use after_id=0 on the first page.
SELECT s.work_id,s.title,s.work_type,s.release_value,s.mean_score,s.votes
FROM pj2.v_stats s
WHERE (%(type)s::text IS NULL OR s.work_type=%(type)s)
  AND (%(tag_id)s::bigint IS NULL OR EXISTS (
       SELECT FROM pj2.v_work_tags t WHERE t.work_id=s.work_id AND t.tag_id=%(tag_id)s))
  AND (%(pattern)s::text IS NULL OR s.title ILIKE %(pattern)s ESCAPE '!')
  AND s.work_id>%(after_id)s
ORDER BY s.work_id LIMIT %(limit)s;

-- Q02 pj2_app: get details, labels, credits and local statistics in one row.
SELECT * FROM pj2.v_catalog WHERE work_id=%(work)s;

-- Q03 pj2_app: required local leaderboard.
SELECT * FROM pj2.v_stats WHERE votes>0
ORDER BY mean_score DESC,votes DESC,work_id LIMIT %(limit)s;

-- Q04 pj2_app: optional reference board for a single source and scale.
SELECT * FROM pj2.v_reference
WHERE source_id=%(source)s AND namespace=%(namespace)s
  AND scale_min=%(minimum)s AND scale_max=%(maximum)s
ORDER BY score DESC,voter_count DESC NULLS LAST,record_id LIMIT %(limit)s;

-- Q05 pj2_app: optional weighted board; not used by Q03.
WITH prior AS (
    SELECT sum(mean_score*votes)/nullif(sum(votes),0) AS mu FROM pj2.v_stats
)
SELECT s.*,(s.votes*s.mean_score+%(weight)s::numeric*p.mu)/(s.votes+%(weight)s) AS weighted
FROM pj2.v_stats s CROSS JOIN prior p
WHERE %(min_votes)s::bigint>=1 AND s.votes>=%(min_votes)s
  AND %(weight)s::numeric>0 AND %(weight)s<'Infinity'::numeric
ORDER BY weighted DESC,s.votes DESC,s.work_id LIMIT %(limit)s;

-- Q06 pj2_app: private status, rating and review records.
SELECT * FROM pj2.my_records(%(d)s) ORDER BY work_id;

-- Q07 pj2_app: pass both cursor fields as None for the first page.
SELECT * FROM pj2.v_reviews WHERE work_id=%(work)s
  AND (%(before_time)s::timestamptz IS NULL
       OR (created_at,review_id)<(%(before_time)s,%(before_id)s::bigint))
ORDER BY created_at DESC,review_id DESC LIMIT %(limit)s;

-- Q08 pj2_app: the owner is the public profile being viewed.
SELECT * FROM pj2.v_collections WHERE owner_id=%(owner)s
ORDER BY created_at DESC,collection_id DESC,added_at,work_id;

-- Q09 pj2_app: only my following and followers.
SELECT * FROM pj2.my_network(%(d)s) ORDER BY direction,followed_at DESC,user_id;

-- Q10 pj2_app: recent publications by current follows.
SELECT * FROM pj2.my_feed(%(d)s,%(limit)s) ORDER BY created_at DESC,kind DESC,event_id DESC;

-- Q11a pj2_app: approved external scores.
SELECT * FROM pj2.v_reference WHERE work_id=%(work)s ORDER BY source_id,namespace,record_id;

-- Q11b pj2_app: approved external reviews, independent of local likes.
SELECT * FROM pj2.v_external_reviews WHERE work_id=%(work)s ORDER BY observed_at DESC,record_id,comment_key;

-- Q12 pj2_app: authenticated identity without direct session access.
SELECT * FROM pj2.me(%(d)s);

-- Q13 pj2_app: tag filter options.
SELECT DISTINCT tag_id,tag_key FROM pj2.v_work_tags ORDER BY tag_key,tag_id;

-- Q14 pj2_app: public accounts, no username keys or hashes.
SELECT user_id,nickname FROM pj2.v_people WHERE user_id>%(after_id)s ORDER BY user_id LIMIT %(limit)s;

-- I01 pj2_ingest: bind a psycopg.types.json.Jsonb payload and an aware datetime.
SELECT pj2.import_work(%(source)s,%(batch)s,%(observed_at)s,%(item)s) AS work_id;

-- I02 pj2_ingest: reconcile a batch.
SELECT * FROM pj2.v_import_receipts WHERE source_code=%(source)s AND batch_key=%(batch)s ORDER BY record_id;
