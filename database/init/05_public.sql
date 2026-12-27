-- Public entry points. No login keys, password hashes or session digests.
CREATE VIEW pj2.v_work_tags WITH (security_barrier=true) AS
SELECT wt.work_id,t.tag_id,t.tag_key
FROM pj2.work_tags wt JOIN pj2.tags t USING(tag_id)
JOIN pj2.works w USING(work_id) WHERE w.state='active';

-- Reduce each many-to-many relation separately. One row per active work.
CREATE VIEW pj2.v_catalog WITH (security_barrier=true) AS
SELECT s.*,w.original_title,w.synopsis,
       m.runtime_min,m.cut_label,b.isbn,b.publisher,b.edition,b.pages,u.label_name,u.medium,
       ARRAY(SELECT t.tag_key FROM pj2.v_work_tags t WHERE t.work_id=s.work_id
             ORDER BY t.tag_key,t.tag_id) AS tags,
       coalesce((SELECT jsonb_agg(jsonb_build_object(
                       'id',a.creator_id,'name',a.name,'role',c.role,'position',c.position)
                       ORDER BY c.role,c.position NULLS LAST,c.creator_id)
                 FROM pj2.work_credits c JOIN pj2.creators a USING(creator_id)
                 WHERE c.work_id=s.work_id),'[]'::jsonb) AS credits,
       (SELECT count(*) FROM pj2.reviews r WHERE r.work_id=s.work_id) AS review_count
FROM pj2.v_stats s JOIN pj2.works w USING(work_id)
LEFT JOIN pj2.movie_details m USING(work_id)
LEFT JOIN pj2.book_details b USING(work_id)
LEFT JOIN pj2.music_details u USING(work_id);

CREATE VIEW pj2.v_reviews WITH (security_barrier=true) AS
SELECT r.review_id,r.work_id,r.body,r.created_at,r.updated_at,
       CASE WHEN u.enabled THEN u.user_id END AS author_id,
       CASE WHEN u.enabled THEN u.nickname ELSE '已停用用户' END AS author,
       (SELECT count(*) FROM pj2.review_likes l WHERE l.review_id=r.review_id) AS likes
FROM pj2.reviews r JOIN pj2.works w USING(work_id) JOIN pj2.users u USING(user_id)
WHERE w.state='active';

CREATE VIEW pj2.v_collections WITH (security_barrier=true) AS
SELECT c.collection_id,c.owner_id,u.nickname,c.name,c.description,c.created_at,
       i.work_id,i.title,i.reason,i.added_at
FROM pj2.collections c JOIN pj2.users u ON u.user_id=c.owner_id AND u.enabled
LEFT JOIN (
    SELECT ci.collection_id,ci.work_id,ci.reason,ci.added_at,w.title
    FROM pj2.collection_items ci JOIN pj2.works w USING(work_id)
    WHERE w.state='active'
) i USING(collection_id);

-- Only a public identity is needed to find a user to follow.
CREATE VIEW pj2.v_people WITH (security_barrier=true) AS
SELECT user_id,nickname FROM pj2.users WHERE enabled;

-- Importer can reconcile its authorized sources without reading external review text.
CREATE VIEW pj2.v_import_receipts WITH (security_barrier=true) AS
SELECT s.source_code,b.batch_key,b.state AS batch_state,r.namespace,r.external_id,
       r.record_id,r.work_id,w.state AS work_state,o.observed_at,o.payload_digest,
       ARRAY(SELECT t.tag_key FROM pj2.work_tags wt JOIN pj2.tags t USING(tag_id)
             WHERE wt.work_id=r.work_id ORDER BY t.tag_key,t.tag_id) AS tags,
       coalesce((SELECT jsonb_agg(jsonb_build_object(
                       'creator_id',c.creator_id,'name',a.name,'kind',a.kind,
                       'role',c.role,'position',c.position)
                       ORDER BY c.role,c.position NULLS LAST,c.creator_id)
                 FROM pj2.work_credits c JOIN pj2.creators a USING(creator_id)
                 WHERE c.work_id=r.work_id),'[]'::jsonb) AS credits
FROM pj2.record_observations o JOIN pj2.source_records r USING(record_id)
JOIN pj2.sources s USING(source_id) JOIN pj2.import_batches b USING(batch_id)
JOIN pj2.works w USING(work_id) WHERE s.permitted;
