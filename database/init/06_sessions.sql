-- Owned by pj2_guard. Only the auth service can register, look up a hash or issue a session.
CREATE FUNCTION pj2.register_account(p_key text, p_nickname text, p_hash text)
RETURNS bigint LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    INSERT INTO pj2.users(username_key,nickname,password_hash)
    VALUES (p_key,p_nickname,p_hash) RETURNING user_id
$$;

CREATE FUNCTION pj2.issue_session(p_user bigint, p_digest bytea, p_expires timestamptz)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    INSERT INTO pj2.sessions(user_id,token_digest,expires_at) VALUES (p_user,p_digest,p_expires)
$$;

-- This helper is private. Only the server computes a digest of a random bearer token.
CREATE FUNCTION pj2.actor(d bytea, exclusive_lock boolean) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE u bigint; ok boolean;
BEGIN
 SELECT user_id INTO u FROM pj2.sessions WHERE token_digest=d;
 IF exclusive_lock THEN SELECT enabled INTO ok FROM pj2.users WHERE user_id=u FOR UPDATE;
 ELSE SELECT enabled INTO ok FROM pj2.users WHERE user_id=u FOR SHARE; END IF;
 IF ok IS TRUE THEN
   PERFORM 1 FROM pj2.sessions WHERE token_digest=d AND user_id=u AND revoked_at IS NULL
    AND issued_at<=clock_timestamp() AND expires_at>clock_timestamp() FOR SHARE;
   IF FOUND THEN RETURN u; END IF;
 END IF;
 RAISE EXCEPTION 'Invalid session' USING ERRCODE='42501';
END $$;
CREATE FUNCTION pj2.interact(d bytea,op text,target bigint,val text DEFAULT NULL) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE u bigint; w bigint;
BEGIN
 u:=pj2.actor(d,false);
 IF op IN ('like','unlike') THEN
   SELECT work_id INTO w FROM pj2.reviews WHERE review_id=target;
 ELSE w:=target; END IF;
 PERFORM 1 FROM pj2.works WHERE work_id=w AND state='active' FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable' USING ERRCODE='23514'; END IF;
 IF op IN ('rate','rerate') AND (val IS NULL OR val !~ '^[1-5]$') THEN
   RAISE EXCEPTION 'Invalid stars' USING ERRCODE='23514';
 END IF;
 CASE op
 WHEN 'rate' THEN INSERT INTO pj2.ratings(user_id,work_id,stars) VALUES(u,w,val::numeric);
 WHEN 'rerate' THEN UPDATE pj2.ratings SET stars=val::numeric WHERE user_id=u AND work_id=w;
 WHEN 'unrate' THEN DELETE FROM pj2.ratings WHERE user_id=u AND work_id=w;
 WHEN 'review' THEN INSERT INTO pj2.reviews(user_id,work_id,body) VALUES(u,w,val);
 WHEN 'edit' THEN UPDATE pj2.reviews SET body=val WHERE user_id=u AND work_id=w;
 WHEN 'erase' THEN DELETE FROM pj2.reviews WHERE user_id=u AND work_id=w;
 WHEN 'like' THEN INSERT INTO pj2.review_likes(user_id,review_id) VALUES(u,target);
 WHEN 'unlike' THEN DELETE FROM pj2.review_likes WHERE user_id=u AND review_id=target;
 ELSE RAISE EXCEPTION 'Invalid operation' USING ERRCODE='23514';
 END CASE;
 IF NOT FOUND THEN RAISE EXCEPTION 'No own row' USING ERRCODE='42501'; END IF;
END $$;

CREATE FUNCTION pj2.me(d bytea) RETURNS TABLE(user_id bigint,nickname text,registered_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    RETURN QUERY SELECT u.user_id,u.nickname,u.registered_at FROM pj2.users u WHERE u.user_id=who;
END $$;

CREATE FUNCTION pj2.logout(d bytea,every_device boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE u bigint;
BEGIN
 u:=pj2.actor(d,true);
 UPDATE pj2.sessions SET revoked_at=greatest(issued_at,clock_timestamp())
 WHERE user_id=u AND revoked_at IS NULL AND (every_device OR token_digest=d);
END $$;
CREATE FUNCTION pj2.login_lookup(k text) RETURNS TABLE(uid bigint,ph text)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT user_id,password_hash FROM pj2.users WHERE username_key=k AND enabled
$$;
CREATE FUNCTION pj2.visibility(r bigint,k text,show_it boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM 1 FROM pj2.sources s JOIN pj2.source_records a USING(source_id)
 WHERE a.record_id=r AND (s.permitted OR NOT show_it) FOR SHARE OF s;
 IF NOT FOUND THEN RAISE EXCEPTION 'Source unavailable' USING ERRCODE='23514'; END IF;
 UPDATE pj2.source_reviews SET visible=show_it WHERE record_id=r AND comment_key=k;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unknown comment' USING ERRCODE='23503'; END IF;
END $$;
