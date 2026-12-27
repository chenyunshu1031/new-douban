-- S7: execute inside the checked installation transaction, never as an application role.
SET LOCAL ROLE pj2_owner;
GRANT UPDATE(description) ON pj2.collections TO pj2_guard;
SET LOCAL ROLE pj2_guard;

CREATE FUNCTION pj2.edit_collection(d bytea, p_list bigint, p_name text, p_description text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    UPDATE pj2.collections SET name=p_name, description=p_description
    WHERE collection_id=p_list AND owner_id=who;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Not your collection' USING ERRCODE='42501';
    END IF;
END;
$fn$;

-- Return only the current account's likes among the requested public reviews.
CREATE FUNCTION pj2.my_likes(d bytea, p_reviews bigint[])
RETURNS TABLE(review_id bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
DECLARE who bigint := pj2.actor(d,false);
BEGIN
    RETURN QUERY
    SELECT l.review_id FROM pj2.review_likes l
    JOIN pj2.reviews r ON r.review_id=l.review_id
    JOIN pj2.works w ON w.work_id=r.work_id AND w.state='active'
    WHERE l.user_id=who AND l.review_id=ANY(p_reviews);
END;
$fn$;

REVOKE ALL ON FUNCTION pj2.edit_collection(bytea,bigint,text,text), pj2.my_likes(bytea,bigint[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pj2.edit_collection(bytea,bigint,text,text), pj2.my_likes(bytea,bigint[])
    TO pj2_app;
