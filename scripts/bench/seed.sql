-- Empty S9 schemas only. No random(), no real profiles, no login sessions.
INSERT INTO works(work_type,title,release_value,synopsis,state)
SELECT 'movie','【合成】S9-'||lpad(i::text,6,'0'),'2025','S9 synthetic','active'
FROM generate_series(1,@N@) i ORDER BY i;
INSERT INTO movie_details(work_id,runtime_min) SELECT work_id,90 FROM works;
INSERT INTO users(username_key,nickname,password_hash,registered_at)
SELECT 'synthetic_'||i,'【合成】用户'||i,'$argon2id$SYNTHETIC-disabled','2025-01-01 UTC'
FROM generate_series(1,2101) i ORDER BY i;
INSERT INTO tags(tag_key) SELECT 'tag-'||i FROM generate_series(1,23) i ORDER BY i;
INSERT INTO work_tags VALUES (1,4),(1,5),(2,4);
INSERT INTO work_tags
SELECT i,4+(i%10) FROM generate_series(5,@N@) i
UNION ALL SELECT i,14+(i%10) FROM generate_series(5,@N@) i
UNION ALL SELECT i,1 FROM generate_series(5,4+greatest(1,@N@/1000)) i
UNION ALL SELECT i,2 FROM generate_series(5,4+@N@/10) i
UNION ALL SELECT i,3 FROM generate_series(5,4+@N@*6/10) i;
INSERT INTO follows(follower_id,followee_id,followed_at)
SELECT 1,i,'2025-01-01 UTC' FROM generate_series(2,6) i;
WITH votes(w,u,s) AS (
  VALUES (1,2,5),(1,3,5),(1,4,2),(2,2,1),(4,2,5),(4,3,1)
  UNION ALL
  SELECT i,CASE WHEN j=1 THEN 2 ELSE 7+(17*i+j*37)%1990 END,1+(i*13+j*7)%5
  FROM generate_series(5,@N@-1) i CROSS JOIN generate_series(1,12) j
  UNION ALL SELECT @N@,i,1+i%5 FROM generate_series(1,2000) i
), timed AS (
 SELECT *,timestamptz '2025-01-02 UTC'+((w+u)%703)*interval '1 second' AS t FROM votes
)
INSERT INTO ratings(work_id,user_id,stars,created_at,updated_at)
SELECT w,u,s,t,t FROM timed ORDER BY w,u;
WITH notes(w,u) AS (
 VALUES (1,2),(1,4),(2,2)
 UNION ALL SELECT i,CASE WHEN j=1 THEN 2 ELSE 7+(17*i+j*37)%1990 END
 FROM generate_series(5,@N@-1) i CROSS JOIN generate_series(1,3) j
 UNION ALL SELECT @N@,i FROM generate_series(1,2000) i
), timed AS (
 SELECT *,timestamptz '2025-01-02 UTC'+((w+u)%703)*interval '1 second' AS t FROM notes
)
INSERT INTO reviews(work_id,user_id,body,created_at,updated_at)
SELECT w,u,'【合成】短评'||u,t,t FROM timed ORDER BY w,u;
SET CONSTRAINTS ALL IMMEDIATE;
