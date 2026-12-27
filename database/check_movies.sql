-- 在 pgAdmin 中选中本机 new_douban_test 或带 S10 标记的独立复现库，以可读来源表的身份执行。
-- 只读，每条来源映射一行。直接展示本机记录，不发起站点请求。
SELECT count(*) OVER () AS "总数",
       CASE WHEN b.batch_key LIKE 'douban_movie:top10-%-saved_html' THEN '榜单 DOM + 手动保存 HTML'
            WHEN b.batch_key LIKE 'douban_movie:top10-%-selected_detail_dom' THEN '榜单 DOM + 已选详情 DOM'
            WHEN b.batch_key LIKE 'douban_movie:top250-%' THEN 'Top250 扩展自动采集'
            WHEN b.batch_key LIKE 'douban_movie:pw-%' THEN 'Playwright 有界面'
            WHEN b.batch_key LIKE 'douban_movie:httpx-%' THEN 'HTTPX'
            WHEN b.batch_key LIKE 'douban_movie:saved-%' THEN '手动 HTML 备用'
            ELSE '未标注' END AS "输入方式",
       b.batch_key AS "批次",
       w.work_id AS "作品号", w.title AS "片名", w.release_value AS "发行时间",
       (SELECT string_agg(credit->>'name', '、' ORDER BY (credit->>'position')::int)
          FROM jsonb_array_elements(w.credits) AS director(credit)
         WHERE credit->>'role' = '导演') AS "导演",
       w.tags AS "标签", w.synopsis AS "简介摘录",
       ref.score AS "豆瓣评分", ref.scale_max AS "豆瓣满分", ref.voter_count AS "豆瓣评分人数",
       ext.n AS "外部短评数", ext.bodies AS "外部短评摘录",
       w.votes AS "本站票数", w.mean_score AS "本站均分", w.review_count AS "本站短评数",
       r.external_id AS "条目号", r.locator AS "来源链接", ref.observed_at AS "观测时间"
FROM pj2.sources AS src
JOIN pj2.source_records AS r USING (source_id)
JOIN pj2.v_catalog AS w ON w.work_id = r.work_id
LEFT JOIN pj2.v_reference AS ref ON ref.record_id = r.record_id
LEFT JOIN pj2.import_batches AS b ON b.batch_id = ref.batch_id
LEFT JOIN LATERAL (
    SELECT count(*) AS n, array_agg(e.body ORDER BY e.comment_key) AS bodies
    FROM pj2.v_external_reviews AS e WHERE e.record_id = r.record_id
) AS ext ON true
WHERE (current_database() = 'new_douban_test' OR
       (current_database() = 'new_douban_repro' AND EXISTS (
         SELECT FROM pg_catalog.pg_database d WHERE d.datname=current_database()
           AND pg_catalog.shobj_description(d.oid,'pg_database')='PJ2:S10:REPRO:v1')))
  AND src.source_code = 'douban_movie' AND r.namespace = 'movie' AND w.work_type = 'movie'
ORDER BY w.work_id;
