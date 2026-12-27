-- Create each function under its final owner. Only the table owner attaches triggers.
CREATE FUNCTION pj2.keep_authorship() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  IF (pg_catalog.to_jsonb(NEW) - TG_ARGV[0] - 'updated_at') IS DISTINCT FROM
     (pg_catalog.to_jsonb(OLD) - TG_ARGV[0] - 'updated_at') THEN
    RAISE EXCEPTION 'Immutable identity or publication time' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
  END IF;
  NEW.updated_at := greatest(OLD.updated_at, pg_catalog.clock_timestamp());
  RETURN NEW;
END;
$fn$;

CREATE FUNCTION pj2.lifecycle() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
 IF TG_TABLE_NAME='works' THEN
   IF TG_OP='INSERT' THEN
     IF NEW.state='draft' THEN RETURN NEW; END IF;
   ELSIF NEW.work_id=OLD.work_id AND NEW.work_type=OLD.work_type AND
     (NEW.state=OLD.state OR (OLD.state,NEW.state) IN
     (('draft','active'),('active','retired'),('retired','active'))) THEN RETURN NEW;
   END IF;
 ELSIF TG_TABLE_NAME='import_batches' THEN
   IF TG_OP='INSERT' THEN
     IF NEW.state='pending' THEN RETURN NEW; END IF;
   ELSIF OLD.state='pending' AND NEW.state IN ('accepted','failed')
     AND (pg_catalog.to_jsonb(NEW)-'state')=(pg_catalog.to_jsonb(OLD)-'state') THEN RETURN NEW;
   END IF;
 END IF;
 RAISE EXCEPTION 'Invalid lifecycle or immutable mapping' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
END;
$fn$;

SET LOCAL ROLE pj2_guard;
CREATE FUNCTION pj2.guard_like() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE author_id bigint;
BEGIN
  IF TG_OP='UPDATE' THEN
    IF NEW IS DISTINCT FROM OLD THEN
      RAISE EXCEPTION 'Replace an edge by removing and adding' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
    END IF;
  END IF;
  SELECT user_id INTO author_id FROM pj2.reviews
    WHERE review_id=NEW.review_id FOR KEY SHARE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Missing review' USING ERRCODE='23503', CONSTRAINT='fk_review_likes_review_id';
  END IF;
  IF author_id=NEW.user_id THEN
    RAISE EXCEPTION 'Self like' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
  END IF;
  RETURN NEW;
END;
$fn$;

CREATE FUNCTION pj2.guard_session() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE account_enabled boolean;
BEGIN
  IF TG_OP='INSERT' THEN
    SELECT u.enabled INTO account_enabled FROM pj2.users u
     WHERE u.user_id=NEW.user_id FOR SHARE;
    IF NOT FOUND OR account_enabled IS NOT TRUE THEN
      RAISE EXCEPTION 'No active account' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
    END IF;
  ELSIF (pg_catalog.to_jsonb(NEW)-'revoked_at') IS DISTINCT FROM (pg_catalog.to_jsonb(OLD)-'revoked_at')
     OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
    RAISE EXCEPTION 'Immutable session' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
  END IF;
  RETURN NEW;
END;
$fn$;

CREATE FUNCTION pj2.disable_sessions() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  -- A previous transaction snapshot could miss a just-issued session.
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION 'Disable accounts at READ COMMITTED only' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
  END IF;
  UPDATE pj2.sessions SET revoked_at=greatest(pg_catalog.clock_timestamp(),issued_at)
   WHERE user_id=OLD.user_id AND revoked_at IS NULL;
  RETURN NEW;
END;
$fn$;

CREATE FUNCTION pj2.check_ingest() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE sid bigint; allowed boolean; phase text;
BEGIN
 IF TG_OP <> 'INSERT' THEN
   RAISE EXCEPTION 'Append only' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
 END IF;
 IF TG_TABLE_NAME='source_records' THEN sid:=NEW.source_id;
 ELSE
   SELECT r.source_id INTO sid FROM pj2.source_records r WHERE r.record_id=NEW.record_id;
   IF NOT FOUND THEN RAISE EXCEPTION 'Unknown mapping' USING ERRCODE='23503', CONSTRAINT=TG_NAME; END IF;
 END IF;
 SELECT s.permitted INTO allowed FROM pj2.sources s WHERE s.source_id=sid FOR SHARE;
 IF allowed IS NOT TRUE THEN
   RAISE EXCEPTION 'Source closed' USING ERRCODE='23514', CONSTRAINT=TG_NAME;
 END IF;
 IF TG_TABLE_NAME NOT IN ('source_records','source_reviews') THEN
   SELECT b.state INTO phase FROM pj2.import_batches b WHERE b.batch_id=NEW.batch_id FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'Unknown batch' USING ERRCODE='23503', CONSTRAINT=TG_NAME; END IF;
   IF phase <> 'pending' THEN RAISE EXCEPTION 'Batch closed' USING ERRCODE='23514', CONSTRAINT=TG_NAME; END IF;
 END IF;
 RETURN NEW;
END;
$fn$;
GRANT EXECUTE ON FUNCTION pj2.guard_like(), pj2.guard_session(),
    pj2.disable_sessions(), pj2.check_ingest() TO pj2_owner;

SET LOCAL ROLE pj2_owner;
CREATE TRIGGER tr_ratings_edit BEFORE UPDATE ON pj2.ratings
FOR EACH ROW EXECUTE FUNCTION pj2.keep_authorship('stars');
CREATE TRIGGER tr_reviews_edit BEFORE UPDATE ON pj2.reviews
FOR EACH ROW EXECUTE FUNCTION pj2.keep_authorship('body');
CREATE TRIGGER tr_review_likes_guard BEFORE INSERT OR UPDATE ON pj2.review_likes
FOR EACH ROW EXECUTE FUNCTION pj2.guard_like();
CREATE TRIGGER tr_sessions_guard BEFORE INSERT OR UPDATE ON pj2.sessions
FOR EACH ROW EXECUTE FUNCTION pj2.guard_session();
CREATE TRIGGER tr_users_disable AFTER UPDATE OF enabled ON pj2.users
FOR EACH ROW WHEN (OLD.enabled AND NOT NEW.enabled)
EXECUTE FUNCTION pj2.disable_sessions();
CREATE TRIGGER tr_work_state BEFORE INSERT OR UPDATE ON pj2.works
 FOR EACH ROW EXECUTE FUNCTION pj2.lifecycle();
CREATE TRIGGER tr_batch_state BEFORE INSERT OR UPDATE ON pj2.import_batches
 FOR EACH ROW EXECUTE FUNCTION pj2.lifecycle();
CREATE TRIGGER tr_mapping_fixed BEFORE UPDATE OR DELETE ON pj2.source_records
 FOR EACH ROW EXECUTE FUNCTION pj2.lifecycle();
CREATE TRIGGER tr_in_source_records BEFORE INSERT ON pj2.source_records
 FOR EACH ROW EXECUTE FUNCTION pj2.check_ingest();
CREATE TRIGGER tr_in_source_reviews BEFORE INSERT ON pj2.source_reviews
 FOR EACH ROW EXECUTE FUNCTION pj2.check_ingest();
CREATE TRIGGER tr_in_record_observations BEFORE INSERT OR UPDATE OR DELETE ON pj2.record_observations
 FOR EACH ROW EXECUTE FUNCTION pj2.check_ingest();
CREATE TRIGGER tr_in_review_observations BEFORE INSERT OR UPDATE OR DELETE ON pj2.review_observations
 FOR EACH ROW EXECUTE FUNCTION pj2.check_ingest();
CREATE TRIGGER tr_in_source_rating_snapshots BEFORE INSERT OR UPDATE OR DELETE ON pj2.source_rating_snapshots
 FOR EACH ROW EXECUTE FUNCTION pj2.check_ingest();
