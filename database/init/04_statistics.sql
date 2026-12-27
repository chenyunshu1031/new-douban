-- Owner views. Calculate local votes before joining any many-to-many relations.
-- Aggregate votes at work grain only. Account disablement retains published contributions.
CREATE VIEW pj2.v_stats WITH (security_barrier=true) AS
SELECT w.work_id,w.title,w.work_type,w.release_value,
       a.mean_score,coalesce(a.votes,0) AS votes,
       coalesce(a.s1,0) AS s1,coalesce(a.s2,0) AS s2,coalesce(a.s3,0) AS s3,
       coalesce(a.s4,0) AS s4,coalesce(a.s5,0) AS s5
FROM pj2.works w LEFT JOIN (
 SELECT work_id,avg(stars) AS mean_score,count(*) AS votes,
        count(*) FILTER (WHERE stars=1) AS s1,count(*) FILTER (WHERE stars=2) AS s2,
        count(*) FILTER (WHERE stars=3) AS s3,count(*) FILTER (WHERE stars=4) AS s4,
        count(*) FILTER (WHERE stars=5) AS s5
 FROM pj2.ratings GROUP BY work_id
) a USING(work_id) WHERE w.state='active';

CREATE VIEW pj2.v_reference WITH (security_barrier=true) AS
SELECT DISTINCT ON (r.record_id) r.work_id,r.source_id,r.namespace,r.record_id,
       o.observed_at,s.batch_id,s.score,s.scale_min,s.scale_max,s.voter_count
FROM pj2.source_records r
JOIN pj2.sources src ON src.source_id=r.source_id AND src.permitted
JOIN pj2.works w ON w.work_id=r.work_id AND w.state='active'
JOIN pj2.record_observations o ON o.record_id=r.record_id
JOIN pj2.source_rating_snapshots s ON s.record_id=o.record_id AND s.batch_id=o.batch_id
JOIN pj2.import_batches b ON b.batch_id=o.batch_id AND b.state='accepted'
ORDER BY r.record_id,o.observed_at DESC,s.batch_id DESC;

CREATE VIEW pj2.v_external_reviews WITH (security_barrier=true) AS
SELECT * FROM (
 SELECT DISTINCT ON (x.record_id,x.comment_key) r.work_id,r.source_id,r.namespace,
        x.record_id,x.comment_key,o.observed_at,x.batch_id,x.body
 FROM pj2.review_observations x
 JOIN pj2.source_reviews sr USING(record_id,comment_key)
 JOIN pj2.record_observations o USING(record_id,batch_id)
 JOIN pj2.source_records r USING(record_id)
 JOIN pj2.sources src ON src.source_id=r.source_id AND src.permitted
 JOIN pj2.works w ON w.work_id=r.work_id AND w.state='active'
 JOIN pj2.import_batches b ON b.batch_id=x.batch_id AND b.state='accepted'
 WHERE sr.visible
 ORDER BY x.record_id,x.comment_key,o.observed_at DESC,x.batch_id DESC
) latest WHERE body IS NOT NULL;
