-- Private helper. A new title always starts as a draft. Do not collapse namesakes.
CREATE FUNCTION pj2.new_draft(item jsonb) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    wid bigint; cid bigint; tid bigint; tag text; person jsonb; credit jsonb;
    details jsonb := item->'details';
BEGIN
    IF jsonb_typeof(details) IS DISTINCT FROM 'object'
       OR jsonb_typeof(item->'creators') IS DISTINCT FROM 'array'
       OR jsonb_typeof(item->'tags') IS DISTINCT FROM 'array'
       OR item->'creators'='[]'::jsonb OR item->'tags'='[]'::jsonb THEN
        RAISE EXCEPTION 'Missing details, creators or tags' USING ERRCODE='22023';
    END IF;
    INSERT INTO pj2.works(work_type,title,original_title,release_value,synopsis)
    VALUES(item->>'work_type',item->>'title',item->>'original_title',
           item->>'release_value',item->>'synopsis') RETURNING work_id INTO wid;
    CASE item->>'work_type'
        WHEN 'movie' THEN
            INSERT INTO pj2.movie_details(work_id,runtime_min,cut_label)
            VALUES(wid,(details->>'runtime_min')::integer,details->>'cut_label');
        WHEN 'book' THEN
            INSERT INTO pj2.book_details(work_id,isbn,publisher,edition,pages)
            VALUES(wid,details->>'isbn',details->>'publisher',details->>'edition',(details->>'pages')::integer);
        WHEN 'music' THEN
            INSERT INTO pj2.music_details(work_id,label_name,medium)
            VALUES(wid,details->>'label_name',details->>'medium');
    END CASE;
    FOR person IN SELECT value FROM jsonb_array_elements(item->'creators') LOOP
        IF jsonb_typeof(person->'credits') IS DISTINCT FROM 'array' OR person->'credits'='[]'::jsonb THEN
            RAISE EXCEPTION 'A creator needs a credit' USING ERRCODE='22023';
        END IF;
        cid := (person->>'creator_id')::bigint;
        IF cid IS NULL THEN
            INSERT INTO pj2.creators(name,kind) VALUES(person->>'name',person->>'kind')
            RETURNING creator_id INTO cid;
        ELSIF NOT EXISTS (SELECT FROM pj2.creators WHERE creator_id=cid
                          AND name=person->>'name' AND kind=person->>'kind') THEN
            RAISE EXCEPTION 'Unverified creator identity' USING ERRCODE='23503';
        END IF;
        FOR credit IN SELECT value FROM jsonb_array_elements(person->'credits') LOOP
            INSERT INTO pj2.work_credits(work_id,creator_id,role,position)
            VALUES(wid,cid,credit->>'role',(credit->>'position')::integer);
        END LOOP;
    END LOOP;
    IF EXISTS (SELECT FROM jsonb_array_elements(item->'tags') WHERE jsonb_typeof(value)<>'string') THEN
        RAISE EXCEPTION 'Invalid tag' USING ERRCODE='22023';
    END IF;
    FOR tag IN SELECT DISTINCT value FROM jsonb_array_elements_text(item->'tags') ORDER BY value LOOP
        INSERT INTO pj2.tags(tag_key) VALUES(tag) ON CONFLICT (tag_key) DO NOTHING;
        SELECT tag_id INTO STRICT tid FROM pj2.tags WHERE tag_key=tag;
        INSERT INTO pj2.work_tags(work_id,tag_id) VALUES(wid,tid);
    END LOOP;
    RETURN wid;
END $$;

-- One call = one complete observation. Caller wraps all items of a small batch in one transaction.
CREATE FUNCTION pj2.import_work(p_source text,p_batch text,p_observed timestamptz,item jsonb)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    sid bigint; bid bigint; rid bigint; wid bigint; phase text;
    place text; prev_time timestamptz; prev_hash bytea; digest_value bytea;
    rating jsonb := item->'rating'; ext jsonb;
BEGIN
    IF current_setting('transaction_isolation')<>'read committed' THEN
        RAISE EXCEPTION 'Import at READ COMMITTED only' USING ERRCODE='25000';
    END IF;
    IF jsonb_typeof(item) IS DISTINCT FROM 'object' OR p_observed IS NULL OR NOT isfinite(p_observed)
       OR jsonb_typeof(rating) IS DISTINCT FROM 'object'
       OR jsonb_typeof(item->'reviews') IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'Invalid item, rating, reviews or time' USING ERRCODE='22023';
    END IF;
    -- Lock before looking up the external key. Concurrent imports cannot create orphan works.
    SELECT source_id INTO sid FROM pj2.sources WHERE source_code=p_source AND permitted FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Unapproved source' USING ERRCODE='42501'; END IF;
    INSERT INTO pj2.import_batches(batch_key) VALUES(p_batch) ON CONFLICT(batch_key) DO NOTHING;
    SELECT batch_id,state INTO STRICT bid,phase FROM pj2.import_batches WHERE batch_key=p_batch FOR UPDATE;
    IF phase='failed' THEN RAISE EXCEPTION 'Failed batch is closed' USING ERRCODE='23514'; END IF;

    SELECT record_id,work_id,locator INTO rid,wid,place FROM pj2.source_records
    WHERE source_id=sid AND namespace=item->>'namespace' AND external_id=item->>'external_id';
    digest_value := sha256(convert_to(item::text,'UTF8'));
    IF rid IS NOT NULL THEN
        SELECT observed_at,payload_digest INTO prev_time,prev_hash FROM pj2.record_observations
        WHERE record_id=rid AND batch_id=bid;
        IF FOUND THEN
            IF prev_hash=digest_value AND prev_time=p_observed THEN RETURN wid; END IF;
            RAISE EXCEPTION 'Conflicting replay' USING ERRCODE='23505';
        END IF;
        -- New observations must never silently rewrite the historical work mapping.
        IF place IS DISTINCT FROM item->>'locator'
           OR NOT EXISTS (SELECT FROM pj2.works WHERE work_id=wid AND work_type=item->>'work_type'
                          AND title=item->>'title' AND release_value=item->>'release_value') THEN
            RAISE EXCEPTION 'Source mapping needs review' USING ERRCODE='23514';
        END IF;
    END IF;
    IF phase<>'pending' THEN RAISE EXCEPTION 'Accepted batch is closed' USING ERRCODE='23514'; END IF;
    IF rid IS NULL THEN
        wid := pj2.new_draft(item);
        INSERT INTO pj2.source_records(source_id,namespace,external_id,work_id,locator)
        VALUES(sid,item->>'namespace',item->>'external_id',wid,item->>'locator') RETURNING record_id INTO rid;
    END IF;
    INSERT INTO pj2.record_observations(record_id,batch_id,observed_at,payload_digest)
    VALUES(rid,bid,p_observed,digest_value);
    INSERT INTO pj2.source_rating_snapshots(record_id,batch_id,score,scale_min,scale_max,voter_count)
    VALUES(rid,bid,(rating->>'score')::numeric,(rating->>'scale_min')::numeric,
           (rating->>'scale_max')::numeric,(rating->>'voter_count')::bigint);
    FOR ext IN SELECT value FROM jsonb_array_elements(item->'reviews') LOOP
        IF jsonb_typeof(ext) IS DISTINCT FROM 'object' OR NOT (ext ? 'body')
           OR jsonb_typeof(ext->'body') NOT IN ('string','null') THEN
            RAISE EXCEPTION 'External review needs explicit body or withdrawal' USING ERRCODE='22023';
        END IF;
        INSERT INTO pj2.source_reviews(record_id,comment_key) VALUES(rid,ext->>'comment_key')
        ON CONFLICT(record_id,comment_key) DO NOTHING;
        INSERT INTO pj2.review_observations(record_id,comment_key,batch_id,body)
        VALUES(rid,ext->>'comment_key',bid,ext->>'body');
    END LOOP;
    RETURN wid;
END $$;
