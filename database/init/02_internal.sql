-- Only the NOLOGIN function owner receives these base privileges.
-- A row lock (FOR SHARE / UPDATE) needs UPDATE on at least one column of the locked table.
GRANT SELECT(user_id,username_key,nickname,password_hash,registered_at,enabled),
      INSERT(username_key,nickname,password_hash), UPDATE(nickname) ON pj2.users TO pj2_guard;
GRANT SELECT(user_id,token_digest,issued_at,expires_at,revoked_at),
      INSERT(user_id,token_digest,expires_at), UPDATE(revoked_at) ON pj2.sessions TO pj2_guard;
GRANT SELECT(work_id,state,title,work_type,release_value),
      INSERT(work_type,title,original_title,release_value,synopsis), UPDATE(title) ON pj2.works TO pj2_guard;

GRANT SELECT(rating_id,user_id,work_id,stars,created_at), DELETE, INSERT(user_id,work_id,stars),
      UPDATE(stars) ON pj2.ratings TO pj2_guard;
GRANT SELECT(review_id,user_id,work_id,body,created_at), DELETE, INSERT(user_id,work_id,body),
      UPDATE(body) ON pj2.reviews TO pj2_guard;
GRANT SELECT(review_id,user_id), DELETE, INSERT(user_id,review_id) ON pj2.review_likes TO pj2_guard;
GRANT SELECT(user_id,work_id,status), DELETE, INSERT(user_id,work_id,status), UPDATE(status,changed_at)
    ON pj2.user_work_status TO pj2_guard;
GRANT SELECT(collection_id,owner_id), DELETE, INSERT(owner_id,name,description), UPDATE(name)
    ON pj2.collections TO pj2_guard;
GRANT SELECT(collection_id,work_id), DELETE, INSERT(collection_id,work_id,reason), UPDATE(reason)
    ON pj2.collection_items TO pj2_guard;
GRANT SELECT, DELETE, INSERT(follower_id,followee_id) ON pj2.follows TO pj2_guard;

GRANT INSERT(work_id,runtime_min,cut_label) ON pj2.movie_details TO pj2_guard;
GRANT INSERT(work_id,isbn,publisher,edition,pages) ON pj2.book_details TO pj2_guard;
GRANT INSERT(work_id,label_name,medium) ON pj2.music_details TO pj2_guard;
GRANT SELECT(creator_id,name,kind), INSERT(name,kind) ON pj2.creators TO pj2_guard;
GRANT INSERT(work_id,creator_id,role,position) ON pj2.work_credits TO pj2_guard;
GRANT SELECT(tag_id,tag_key), INSERT(tag_key) ON pj2.tags TO pj2_guard;
GRANT INSERT(work_id,tag_id) ON pj2.work_tags TO pj2_guard;

GRANT SELECT(source_id,source_code,permitted), UPDATE(policy_ref) ON pj2.sources TO pj2_guard;
GRANT SELECT(batch_id,batch_key,state), INSERT(batch_key), UPDATE(state) ON pj2.import_batches TO pj2_guard;
GRANT SELECT(record_id,source_id,namespace,external_id,work_id,locator),
      INSERT(source_id,namespace,external_id,work_id,locator) ON pj2.source_records TO pj2_guard;
GRANT SELECT(record_id,batch_id,observed_at,payload_digest),
      INSERT(record_id,batch_id,observed_at,payload_digest) ON pj2.record_observations TO pj2_guard;
GRANT INSERT(record_id,batch_id,score,scale_min,scale_max,voter_count)
    ON pj2.source_rating_snapshots TO pj2_guard;
GRANT SELECT(record_id,comment_key), INSERT(record_id,comment_key), UPDATE(visible)
    ON pj2.source_reviews TO pj2_guard;
GRANT INSERT(record_id,comment_key,batch_id,body) ON pj2.review_observations TO pj2_guard;
