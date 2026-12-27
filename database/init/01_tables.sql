-- From the reviewed model candidate. Run only via database/schema.sql as pj2_owner.
CREATE TABLE pj2.works (
  work_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  work_type text NOT NULL,
  title text NOT NULL,
  original_title text,
  release_value text NOT NULL,
  synopsis text NOT NULL,
  state text DEFAULT 'draft' NOT NULL,
  required_movie_id bigint GENERATED ALWAYS AS (CASE WHEN state IN ('active', 'retired') AND work_type = 'movie' THEN work_id END) STORED,
  required_book_id bigint GENERATED ALWAYS AS (CASE WHEN state IN ('active', 'retired') AND work_type = 'book' THEN work_id END) STORED,
  required_music_id bigint GENERATED ALWAYS AS (CASE WHEN state IN ('active', 'retired') AND work_type = 'music' THEN work_id END) STORED,
  CONSTRAINT pk_works PRIMARY KEY (work_id),
  CONSTRAINT uq_works UNIQUE (work_id, work_type),
  CONSTRAINT ck_works_work_type CHECK (work_type IN ('movie', 'book', 'music')),
  CONSTRAINT ck_works_title CHECK (char_length(title) BETWEEN 1 AND 320 AND title ~ '[^[:space:]]'),
  CONSTRAINT ck_works_original_title CHECK (char_length(original_title) BETWEEN 1 AND 320 AND original_title ~ '[^[:space:]]'),
  CONSTRAINT ck_works_release_value CHECK (CASE WHEN release_value ~ '^[1-9][0-9]{3}(-(0[1-9]|1[0-2]))?$' THEN true WHEN release_value ~ '^[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}$' THEN make_date(left(release_value,4)::int, substr(release_value,6,2)::int, right(release_value,2)::int) IS NOT NULL ELSE false END),
  CONSTRAINT ck_works_synopsis CHECK (char_length(synopsis) BETWEEN 1 AND 20000 AND synopsis ~ '[^[:space:]]'),
  CONSTRAINT ck_works_state CHECK (state IN ('draft', 'active', 'retired'))
);

CREATE TABLE pj2.movie_details (
  work_id bigint NOT NULL,
  runtime_min integer,
  cut_label text,
  work_type text DEFAULT 'movie' NOT NULL,
  CONSTRAINT pk_movie_details PRIMARY KEY (work_id),
  CONSTRAINT ck_movie_details_runtime_min CHECK (runtime_min > 0),
  CONSTRAINT ck_movie_details_cut_label CHECK (char_length(cut_label) BETWEEN 1 AND 240 AND cut_label ~ '[^[:space:]]'),
  CONSTRAINT ck_movie_details_work_type CHECK (work_type = 'movie'),
  CONSTRAINT fk_movie_details_typed FOREIGN KEY (work_id, work_type) REFERENCES pj2.works (work_id, work_type) ON DELETE CASCADE ON UPDATE NO ACTION
);

CREATE TABLE pj2.book_details (
  work_id bigint NOT NULL,
  isbn text,
  publisher text,
  edition text,
  pages integer,
  work_type text DEFAULT 'book' NOT NULL,
  CONSTRAINT pk_book_details PRIMARY KEY (work_id),
  CONSTRAINT ck_book_details_isbn CHECK (char_length(isbn) BETWEEN 1 AND 240 AND isbn ~ '[^[:space:]]'),
  CONSTRAINT ck_book_details_publisher CHECK (char_length(publisher) BETWEEN 1 AND 240 AND publisher ~ '[^[:space:]]'),
  CONSTRAINT ck_book_details_edition CHECK (char_length(edition) BETWEEN 1 AND 240 AND edition ~ '[^[:space:]]'),
  CONSTRAINT ck_book_details_pages CHECK (pages > 0),
  CONSTRAINT ck_book_details_work_type CHECK (work_type = 'book'),
  CONSTRAINT fk_book_details_typed FOREIGN KEY (work_id, work_type) REFERENCES pj2.works (work_id, work_type) ON DELETE CASCADE ON UPDATE NO ACTION
);

CREATE TABLE pj2.music_details (
  work_id bigint NOT NULL,
  label_name text,
  medium text,
  work_type text DEFAULT 'music' NOT NULL,
  CONSTRAINT pk_music_details PRIMARY KEY (work_id),
  CONSTRAINT ck_music_details_label_name CHECK (char_length(label_name) BETWEEN 1 AND 240 AND label_name ~ '[^[:space:]]'),
  CONSTRAINT ck_music_details_medium CHECK (char_length(medium) BETWEEN 1 AND 240 AND medium ~ '[^[:space:]]'),
  CONSTRAINT ck_music_details_work_type CHECK (work_type = 'music'),
  CONSTRAINT fk_music_details_typed FOREIGN KEY (work_id, work_type) REFERENCES pj2.works (work_id, work_type) ON DELETE CASCADE ON UPDATE NO ACTION
);

CREATE TABLE pj2.creators (
  creator_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  name text NOT NULL,
  kind text NOT NULL,
  CONSTRAINT pk_creators PRIMARY KEY (creator_id),
  CONSTRAINT ck_creators_name CHECK (char_length(name) BETWEEN 1 AND 160 AND name ~ '[^[:space:]]'),
  CONSTRAINT ck_creators_kind CHECK (kind IN ('person', 'group'))
);

CREATE TABLE pj2.work_credits (
  work_id bigint NOT NULL,
  creator_id bigint NOT NULL,
  role text NOT NULL,
  position integer,
  CONSTRAINT pk_work_credits PRIMARY KEY (work_id, creator_id, role),
  CONSTRAINT ck_work_credits_role CHECK (char_length(role) BETWEEN 1 AND 48 AND role = btrim(role) AND role !~ '[,，、]'),
  CONSTRAINT ck_work_credits_position CHECK (position > 0),
  CONSTRAINT fk_work_credits_work_id FOREIGN KEY (work_id) REFERENCES pj2.works (work_id) ON DELETE CASCADE ON UPDATE NO ACTION,
  CONSTRAINT fk_work_credits_creator_id FOREIGN KEY (creator_id) REFERENCES pj2.creators (creator_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.tags (
  tag_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  tag_key text NOT NULL,
  CONSTRAINT pk_tags PRIMARY KEY (tag_id),
  CONSTRAINT uq_tags UNIQUE (tag_key),
  CONSTRAINT ck_tags_tag_key CHECK (char_length(tag_key) BETWEEN 1 AND 80 AND tag_key ~ '[^[:space:]]' AND tag_key = btrim(tag_key))
);

CREATE TABLE pj2.work_tags (
  work_id bigint NOT NULL,
  tag_id bigint NOT NULL,
  CONSTRAINT pk_work_tags PRIMARY KEY (work_id, tag_id),
  CONSTRAINT fk_work_tags_work_id FOREIGN KEY (work_id) REFERENCES pj2.works (work_id) ON DELETE CASCADE ON UPDATE NO ACTION,
  CONSTRAINT fk_work_tags_tag_id FOREIGN KEY (tag_id) REFERENCES pj2.tags (tag_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.users (
  user_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  username_key text NOT NULL,
  nickname text NOT NULL,
  password_hash text NOT NULL,
  registered_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  enabled boolean DEFAULT true NOT NULL,
  CONSTRAINT pk_users PRIMARY KEY (user_id),
  CONSTRAINT uq_users UNIQUE (username_key),
  CONSTRAINT ck_users_username_key CHECK (char_length(username_key) BETWEEN 1 AND 64 AND username_key ~ '[^[:space:]]' AND username_key = btrim(username_key) AND username_key !~ '[[:space:][:cntrl:]]'),
  CONSTRAINT ck_users_nickname CHECK (char_length(nickname) BETWEEN 1 AND 80 AND nickname ~ '[^[:space:]]'),
  CONSTRAINT ck_users_password_hash CHECK (char_length(password_hash) BETWEEN 1 AND 512 AND password_hash ~ '[^[:space:]]' AND password_hash LIKE '$argon2id$%'),
  CONSTRAINT ck_users_registered_at CHECK (isfinite(registered_at))
);

CREATE TABLE pj2.sessions (
  session_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  user_id bigint NOT NULL,
  token_digest bytea NOT NULL,
  issued_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  CONSTRAINT pk_sessions PRIMARY KEY (session_id),
  CONSTRAINT uq_sessions UNIQUE (token_digest),
  CONSTRAINT ck_sessions_token_digest CHECK (octet_length(token_digest) = 32),
  CONSTRAINT ck_sessions_issued_at CHECK (isfinite(issued_at)),
  CONSTRAINT ck_sessions_expires_at CHECK (isfinite(expires_at) AND expires_at > issued_at),
  CONSTRAINT ck_sessions_revoked_at CHECK (isfinite(revoked_at) AND revoked_at >= issued_at),
  CONSTRAINT fk_sessions_user_id FOREIGN KEY (user_id) REFERENCES pj2.users (user_id) ON DELETE CASCADE ON UPDATE NO ACTION
);

CREATE TABLE pj2.ratings (
  rating_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  user_id bigint NOT NULL,
  work_id bigint NOT NULL,
  stars numeric NOT NULL,
  created_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  updated_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  CONSTRAINT pk_ratings PRIMARY KEY (rating_id),
  CONSTRAINT uq_ratings UNIQUE (user_id, work_id),
  CONSTRAINT ck_ratings_stars CHECK (stars BETWEEN 1 AND 5 AND stars = trunc(stars)),
  CONSTRAINT ck_ratings_created_at CHECK (isfinite(created_at)),
  CONSTRAINT ck_ratings_updated_at CHECK (isfinite(updated_at) AND updated_at >= created_at),
  CONSTRAINT fk_ratings_user_id FOREIGN KEY (user_id) REFERENCES pj2.users (user_id) ON DELETE RESTRICT ON UPDATE NO ACTION,
  CONSTRAINT fk_ratings_work_id FOREIGN KEY (work_id) REFERENCES pj2.works (work_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.reviews (
  review_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  user_id bigint NOT NULL,
  work_id bigint NOT NULL,
  body text NOT NULL,
  created_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  updated_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  CONSTRAINT pk_reviews PRIMARY KEY (review_id),
  CONSTRAINT uq_reviews UNIQUE (user_id, work_id),
  CONSTRAINT ck_reviews_body CHECK (char_length(body) BETWEEN 1 AND 4000 AND body ~ '[^[:space:]]'),
  CONSTRAINT ck_reviews_created_at CHECK (isfinite(created_at)),
  CONSTRAINT ck_reviews_updated_at CHECK (isfinite(updated_at) AND updated_at >= created_at),
  CONSTRAINT fk_reviews_user_id FOREIGN KEY (user_id) REFERENCES pj2.users (user_id) ON DELETE RESTRICT ON UPDATE NO ACTION,
  CONSTRAINT fk_reviews_work_id FOREIGN KEY (work_id) REFERENCES pj2.works (work_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.review_likes (
  review_id bigint NOT NULL,
  user_id bigint NOT NULL,
  liked_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  CONSTRAINT pk_review_likes PRIMARY KEY (review_id, user_id),
  CONSTRAINT ck_review_likes_liked_at CHECK (isfinite(liked_at)),
  CONSTRAINT fk_review_likes_review_id FOREIGN KEY (review_id) REFERENCES pj2.reviews (review_id) ON DELETE CASCADE ON UPDATE NO ACTION,
  CONSTRAINT fk_review_likes_user_id FOREIGN KEY (user_id) REFERENCES pj2.users (user_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.user_work_status (
  user_id bigint NOT NULL,
  work_id bigint NOT NULL,
  status text NOT NULL,
  changed_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  CONSTRAINT pk_user_work_status PRIMARY KEY (user_id, work_id),
  CONSTRAINT ck_user_work_status_status CHECK (status IN ('want', 'doing', 'done')),
  CONSTRAINT ck_user_work_status_changed_at CHECK (isfinite(changed_at)),
  CONSTRAINT fk_user_work_status_user_id FOREIGN KEY (user_id) REFERENCES pj2.users (user_id) ON DELETE RESTRICT ON UPDATE NO ACTION,
  CONSTRAINT fk_user_work_status_work_id FOREIGN KEY (work_id) REFERENCES pj2.works (work_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.collections (
  collection_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  owner_id bigint NOT NULL,
  name text NOT NULL,
  description text NOT NULL,
  created_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  CONSTRAINT pk_collections PRIMARY KEY (collection_id),
  CONSTRAINT ck_collections_name CHECK (char_length(name) BETWEEN 1 AND 160 AND name ~ '[^[:space:]]'),
  CONSTRAINT ck_collections_description CHECK (char_length(description) BETWEEN 1 AND 2000 AND description ~ '[^[:space:]]'),
  CONSTRAINT ck_collections_created_at CHECK (isfinite(created_at)),
  CONSTRAINT fk_collections_owner_id FOREIGN KEY (owner_id) REFERENCES pj2.users (user_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.collection_items (
  collection_id bigint NOT NULL,
  work_id bigint NOT NULL,
  reason text,
  added_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  CONSTRAINT pk_collection_items PRIMARY KEY (collection_id, work_id),
  CONSTRAINT ck_collection_items_reason CHECK (char_length(reason) BETWEEN 1 AND 1000 AND reason ~ '[^[:space:]]'),
  CONSTRAINT ck_collection_items_added_at CHECK (isfinite(added_at)),
  CONSTRAINT fk_collection_items_collection_id FOREIGN KEY (collection_id) REFERENCES pj2.collections (collection_id) ON DELETE CASCADE ON UPDATE NO ACTION,
  CONSTRAINT fk_collection_items_work_id FOREIGN KEY (work_id) REFERENCES pj2.works (work_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.follows (
  follower_id bigint NOT NULL,
  followee_id bigint NOT NULL,
  followed_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  CONSTRAINT pk_follows PRIMARY KEY (follower_id, followee_id),
  CONSTRAINT ck_follows_followed_at CHECK (isfinite(followed_at)),
  CONSTRAINT ck_follows_different CHECK (follower_id <> followee_id),
  CONSTRAINT fk_follows_follower_id FOREIGN KEY (follower_id) REFERENCES pj2.users (user_id) ON DELETE RESTRICT ON UPDATE NO ACTION,
  CONSTRAINT fk_follows_followee_id FOREIGN KEY (followee_id) REFERENCES pj2.users (user_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.sources (
  source_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  source_code text NOT NULL,
  policy_ref text NOT NULL,
  permitted boolean DEFAULT false NOT NULL,
  CONSTRAINT pk_sources PRIMARY KEY (source_id),
  CONSTRAINT uq_sources UNIQUE (source_code),
  CONSTRAINT ck_sources_source_code CHECK (char_length(source_code) BETWEEN 1 AND 80 AND source_code ~ '[^[:space:]]' AND source_code = btrim(source_code)),
  CONSTRAINT ck_sources_policy_ref CHECK (char_length(policy_ref) BETWEEN 1 AND 1024 AND policy_ref ~ '[^[:space:]]')
);

CREATE TABLE pj2.source_records (
  record_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  source_id bigint NOT NULL,
  namespace text NOT NULL,
  external_id text NOT NULL,
  work_id bigint NOT NULL,
  locator text NOT NULL,
  CONSTRAINT pk_source_records PRIMARY KEY (record_id),
  CONSTRAINT uq_source_records UNIQUE (source_id, namespace, external_id),
  CONSTRAINT ck_source_records_namespace CHECK (char_length(namespace) BETWEEN 1 AND 80 AND namespace ~ '[^[:space:]]' AND namespace = btrim(namespace)),
  CONSTRAINT ck_source_records_external_id CHECK (char_length(external_id) BETWEEN 1 AND 200 AND external_id ~ '[^[:space:]]' AND external_id = btrim(external_id)),
  CONSTRAINT ck_source_records_locator CHECK (char_length(locator) BETWEEN 1 AND 2048 AND locator ~ '[^[:space:]]'),
  CONSTRAINT fk_source_records_source_id FOREIGN KEY (source_id) REFERENCES pj2.sources (source_id) ON DELETE RESTRICT ON UPDATE NO ACTION,
  CONSTRAINT fk_source_records_work_id FOREIGN KEY (work_id) REFERENCES pj2.works (work_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.import_batches (
  batch_id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  batch_key text NOT NULL,
  started_at timestamptz DEFAULT statement_timestamp() NOT NULL,
  state text DEFAULT 'pending' NOT NULL,
  CONSTRAINT pk_import_batches PRIMARY KEY (batch_id),
  CONSTRAINT uq_import_batches UNIQUE (batch_key),
  CONSTRAINT ck_import_batches_batch_key CHECK (char_length(batch_key) BETWEEN 1 AND 160 AND batch_key ~ '[^[:space:]]' AND batch_key = btrim(batch_key)),
  CONSTRAINT ck_import_batches_started_at CHECK (isfinite(started_at)),
  CONSTRAINT ck_import_batches_state CHECK (state IN ('pending', 'accepted', 'failed'))
);

CREATE TABLE pj2.record_observations (
  record_id bigint NOT NULL,
  batch_id bigint NOT NULL,
  observed_at timestamptz NOT NULL,
  payload_digest bytea NOT NULL,
  CONSTRAINT pk_record_observations PRIMARY KEY (record_id, batch_id),
  CONSTRAINT ck_record_observations_observed_at CHECK (isfinite(observed_at)),
  CONSTRAINT ck_record_observations_payload_digest CHECK (octet_length(payload_digest) = 32),
  CONSTRAINT fk_record_observations_record_id FOREIGN KEY (record_id) REFERENCES pj2.source_records (record_id) ON DELETE RESTRICT ON UPDATE NO ACTION,
  CONSTRAINT fk_record_observations_batch_id FOREIGN KEY (batch_id) REFERENCES pj2.import_batches (batch_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.source_rating_snapshots (
  record_id bigint NOT NULL,
  batch_id bigint NOT NULL,
  score numeric NOT NULL,
  scale_min numeric NOT NULL,
  scale_max numeric NOT NULL,
  voter_count bigint,
  CONSTRAINT pk_source_rating_snapshots PRIMARY KEY (record_id, batch_id),
  CONSTRAINT ck_source_rating_snapshots_score CHECK (score > '-Infinity'::numeric AND score < 'Infinity'::numeric),
  CONSTRAINT ck_source_rating_snapshots_scale_min CHECK (scale_min > '-Infinity'::numeric AND scale_min < 'Infinity'::numeric),
  CONSTRAINT ck_source_rating_snapshots_scale_max CHECK (scale_max > '-Infinity'::numeric AND scale_max < 'Infinity'::numeric),
  CONSTRAINT ck_source_rating_snapshots_voter_count CHECK (voter_count >= 0),
  CONSTRAINT ck_source_rating_snapshots_bounds CHECK (scale_min < scale_max AND score BETWEEN scale_min AND scale_max),
  CONSTRAINT fk_source_rating_snapshots_observation FOREIGN KEY (record_id, batch_id) REFERENCES pj2.record_observations (record_id, batch_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.source_reviews (
  record_id bigint NOT NULL,
  comment_key text NOT NULL,
  visible boolean DEFAULT false NOT NULL,
  CONSTRAINT pk_source_reviews PRIMARY KEY (record_id, comment_key),
  CONSTRAINT ck_source_reviews_comment_key CHECK (char_length(comment_key) BETWEEN 1 AND 200 AND comment_key ~ '[^[:space:]]' AND comment_key = btrim(comment_key)),
  CONSTRAINT fk_source_reviews_record_id FOREIGN KEY (record_id) REFERENCES pj2.source_records (record_id) ON DELETE RESTRICT ON UPDATE NO ACTION
);

CREATE TABLE pj2.review_observations (
  record_id bigint NOT NULL,
  comment_key text NOT NULL,
  batch_id bigint NOT NULL,
  body text,
  CONSTRAINT pk_review_observations PRIMARY KEY (record_id, comment_key, batch_id),
  CONSTRAINT ck_review_observations_comment_key CHECK (char_length(comment_key) BETWEEN 1 AND 200 AND comment_key ~ '[^[:space:]]' AND comment_key = btrim(comment_key)),
  CONSTRAINT ck_review_observations_body CHECK (char_length(body) BETWEEN 1 AND 4000 AND body ~ '[^[:space:]]'),
  CONSTRAINT fk_review_observations_observation FOREIGN KEY (record_id, batch_id) REFERENCES pj2.record_observations (record_id, batch_id) ON DELETE RESTRICT ON UPDATE NO ACTION,
  CONSTRAINT fk_review_observations_comment FOREIGN KEY (record_id, comment_key) REFERENCES pj2.source_reviews (record_id, comment_key) ON DELETE RESTRICT ON UPDATE NO ACTION
);

ALTER TABLE pj2.works ADD CONSTRAINT fk_works_movie FOREIGN KEY (required_movie_id) REFERENCES pj2.movie_details (work_id) ON DELETE NO ACTION ON UPDATE NO ACTION DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE pj2.works ADD CONSTRAINT fk_works_book FOREIGN KEY (required_book_id) REFERENCES pj2.book_details (work_id) ON DELETE NO ACTION ON UPDATE NO ACTION DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE pj2.works ADD CONSTRAINT fk_works_music FOREIGN KEY (required_music_id) REFERENCES pj2.music_details (work_id) ON DELETE NO ACTION ON UPDATE NO ACTION DEFERRABLE INITIALLY DEFERRED;

CREATE INDEX ix_works_type_page ON pj2.works (work_type, work_id) WHERE state='active';
CREATE INDEX ix_work_tags_tag_reverse ON pj2.work_tags (tag_id, work_id);
CREATE INDEX ix_ratings_work_votes ON pj2.ratings (work_id) INCLUDE (stars);
CREATE INDEX ix_ratings_author_feed ON pj2.ratings (user_id, created_at DESC, rating_id DESC);
CREATE INDEX ix_reviews_author_feed ON pj2.reviews (user_id, created_at DESC, review_id DESC);
CREATE INDEX ix_reviews_work_page ON pj2.reviews (work_id, created_at DESC, review_id DESC);
CREATE INDEX ix_follows_fans ON pj2.follows (followee_id, followed_at DESC, follower_id);
CREATE INDEX ix_collections_owner_page ON pj2.collections (owner_id, created_at DESC, collection_id DESC);
CREATE INDEX ix_record_observations_latest ON pj2.record_observations (record_id, observed_at DESC, batch_id DESC);
CREATE INDEX ix_source_records_work_sources ON pj2.source_records (work_id, record_id);
CREATE INDEX ix_review_observations_batch_link ON pj2.review_observations (record_id, batch_id);
CREATE INDEX ix_sessions_active_user ON pj2.sessions (user_id) WHERE revoked_at IS NULL;
