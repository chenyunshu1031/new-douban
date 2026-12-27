-- The session, never an HTTP user_id, supplies the actor.
CREATE FUNCTION pj2.set_status(d bytea, p_work bigint, p_status text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    IF p_status IS NULL THEN
        DELETE FROM pj2.user_work_status WHERE user_id=who AND work_id=p_work;
        RETURN;
    END IF;
    PERFORM 1 FROM pj2.works WHERE work_id=p_work AND state='active' FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable work' USING ERRCODE='23514'; END IF;
    INSERT INTO pj2.user_work_status(user_id,work_id,status) VALUES(who,p_work,p_status)
    ON CONFLICT (user_id,work_id) DO UPDATE SET status=excluded.status,changed_at=clock_timestamp()
    WHERE pj2.user_work_status.status IS DISTINCT FROM excluded.status;
END $$;

CREATE FUNCTION pj2.create_collection(d bytea, p_name text, p_description text) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false); result_id bigint;
BEGIN
    INSERT INTO pj2.collections(owner_id,name,description)
    VALUES(who,p_name,p_description) RETURNING collection_id INTO result_id;
    RETURN result_id;
END $$;

CREATE FUNCTION pj2.delete_collection(d bytea, p_list bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    DELETE FROM pj2.collections WHERE collection_id=p_list AND owner_id=who;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not your collection' USING ERRCODE='42501'; END IF;
END $$;

CREATE FUNCTION pj2.collection_item(d bytea, p_list bigint, p_work bigint,
                                    op text, p_reason text DEFAULT NULL) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    PERFORM 1 FROM pj2.collections WHERE collection_id=p_list AND owner_id=who FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Not your collection' USING ERRCODE='42501'; END IF;
    IF op IN ('add','edit') THEN
        PERFORM 1 FROM pj2.works WHERE work_id=p_work AND state='active' FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable work' USING ERRCODE='23514'; END IF;
    END IF;
    CASE op
        WHEN 'add' THEN
            INSERT INTO pj2.collection_items(collection_id,work_id,reason) VALUES(p_list,p_work,p_reason);
        WHEN 'edit' THEN
            UPDATE pj2.collection_items SET reason=p_reason WHERE collection_id=p_list AND work_id=p_work;
        WHEN 'remove' THEN
            DELETE FROM pj2.collection_items WHERE collection_id=p_list AND work_id=p_work;
        ELSE RAISE EXCEPTION 'Invalid collection operation' USING ERRCODE='23514';
    END CASE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing item' USING ERRCODE='P0002'; END IF;
END $$;

CREATE FUNCTION pj2.set_follow(d bytea, p_other bigint, p_follow boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    IF p_other IS NULL OR p_other=who OR p_follow IS NULL THEN
        RAISE EXCEPTION 'Invalid follow request' USING ERRCODE='23514';
    END IF;
    IF p_follow THEN
        PERFORM 1 FROM pj2.users WHERE user_id=p_other AND enabled FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Unavailable account' USING ERRCODE='23514'; END IF;
        INSERT INTO pj2.follows(follower_id,followee_id) VALUES(who,p_other);
    ELSE
        DELETE FROM pj2.follows WHERE follower_id=who AND followee_id=p_other;
    END IF;
END $$;

CREATE FUNCTION pj2.my_records(d bytea)
RETURNS TABLE(work_id bigint,title text,status text,stars numeric,review_id bigint,body text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    RETURN QUERY
    WITH mine AS (
        SELECT s.work_id FROM pj2.user_work_status s WHERE s.user_id=who
        UNION SELECT r.work_id FROM pj2.ratings r WHERE r.user_id=who
        UNION SELECT v.work_id FROM pj2.reviews v WHERE v.user_id=who
    )
    SELECT w.work_id,w.title,s.status,r.stars,v.review_id,v.body
    FROM mine i JOIN pj2.works w ON w.work_id=i.work_id AND w.state='active'
    LEFT JOIN pj2.user_work_status s ON s.work_id=i.work_id AND s.user_id=who
    LEFT JOIN pj2.ratings r ON r.work_id=i.work_id AND r.user_id=who
    LEFT JOIN pj2.reviews v ON v.work_id=i.work_id AND v.user_id=who;
END $$;

CREATE FUNCTION pj2.my_network(d bytea)
RETURNS TABLE(direction text,user_id bigint,nickname text,followed_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    RETURN QUERY
    SELECT 'following'::text,u.user_id,u.nickname,f.followed_at FROM pj2.follows f
    JOIN pj2.users u ON u.user_id=f.followee_id AND u.enabled WHERE f.follower_id=who
    UNION ALL
    SELECT 'follower'::text,u.user_id,u.nickname,f.followed_at FROM pj2.follows f
    JOIN pj2.users u ON u.user_id=f.follower_id AND u.enabled WHERE f.followee_id=who;
END $$;

-- Use publication time, not edit time. Removed events and unfollowed accounts disappear.
CREATE FUNCTION pj2.my_feed(d bytea,p_limit integer DEFAULT 30)
RETURNS TABLE(user_id bigint,nickname text,work_id bigint,title text,created_at timestamptz,
              kind text,event_id bigint,stars numeric,body text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100 THEN
        RAISE EXCEPTION 'Invalid page size' USING ERRCODE='22023';
    END IF;
    RETURN QUERY
    WITH events AS (
        SELECT r.user_id,r.work_id,r.created_at,'rating'::text AS kind,r.rating_id AS event_id,
               r.stars,NULL::text AS body FROM pj2.ratings r
        UNION ALL
        SELECT v.user_id,v.work_id,v.created_at,'review',v.review_id,NULL::numeric,v.body
        FROM pj2.reviews v
    )
    SELECT u.user_id,u.nickname,w.work_id,w.title,e.created_at,e.kind,e.event_id,e.stars,e.body
    FROM pj2.follows f JOIN events e ON e.user_id=f.followee_id
    JOIN pj2.users u ON u.user_id=e.user_id AND u.enabled
    JOIN pj2.works w ON w.work_id=e.work_id AND w.state='active'
    WHERE f.follower_id=who
    ORDER BY e.created_at DESC,e.kind DESC,e.event_id DESC LIMIT p_limit;
END $$;
