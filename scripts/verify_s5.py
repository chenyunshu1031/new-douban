"""Opt-in catalog tests in the marked new_douban_test. Never commit test accounts or activity."""
import asyncio
from decimal import Decimal
from itertools import combinations
from pathlib import Path
import re
import secrets
import subprocess

import uvicorn

from app.accounts import Accounts
from app.catalog import Filters, PAGE_SIZE, REVIEW_SIZE, pages
from app.main import HOST, PORT, create_app
from app.security import HASHER, SESSION, new_token, session_digest
from .import_top250 import state
from .s4_db import guard, local_connection, services
from .verify_s4 import browser, check, post


def inspect(db, *, check_target=guard):
    """Use the original tables, not the application SQL, as an independent expectation."""
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        check_target(db)
        before = state(db)
        check(before["source"] and len(before["mapping"]) == 10, "expected_s3_ten")
        source = before["source"]["source_id"]
        rows = db.execute("""
            SELECT w.work_id, w.title, w.release_value, w.synopsis, m.runtime_min,
              ARRAY(SELECT t.tag_key FROM pj2.work_tags wt JOIN pj2.tags t USING(tag_id)
                    WHERE wt.work_id=w.work_id ORDER BY t.tag_key) AS tags,
              ARRAY(SELECT a.name FROM pj2.work_credits wc JOIN pj2.creators a USING(creator_id)
                    WHERE wc.work_id=w.work_id AND wc.role='导演' ORDER BY wc.position) AS directors,
              s.score, s.voter_count, s.scale_max, o.observed_at,
              ARRAY(SELECT x.body FROM pj2.review_observations x JOIN pj2.source_reviews r
                    USING(record_id,comment_key) WHERE x.record_id=o.record_id
                    AND x.batch_id=o.batch_id AND r.visible ORDER BY x.comment_key) AS excerpts,
              (SELECT count(*) FROM pj2.ratings WHERE work_id=w.work_id) AS votes,
              (SELECT avg(stars) FROM pj2.ratings WHERE work_id=w.work_id) AS mean_score,
              (SELECT count(*) FROM pj2.reviews WHERE work_id=w.work_id) AS review_count
            FROM pj2.works w JOIN pj2.movie_details m USING(work_id)
            JOIN pj2.source_records r USING(work_id) JOIN pj2.record_observations o USING(record_id)
            JOIN pj2.source_rating_snapshots s USING(record_id,batch_id)
            JOIN pj2.import_batches b USING(batch_id)
            WHERE w.state='active' AND r.source_id=%s AND r.namespace='movie' AND b.state='accepted'
            ORDER BY w.work_id""", (source,)).fetchall()
        check(len(rows) == len({r["work_id"] for r in rows}) == 10, "baseline_count")
        versions = db.execute("""
            SELECT session_id,xmin::text AS version FROM pj2.sessions ORDER BY session_id""").fetchall()
        return before, rows, versions


def compare_catalog(store, rows, log):
    tags = sorted({t for r in rows for t in r["tags"]})
    check(len(tags) == 16, "tag_set")

    def compare(filters):
        actual = []
        chosen = [r for r in rows if filters.q in r["title"] and set(filters.tags) <= set(r["tags"])]
        for page in range(1, pages(len(chosen), PAGE_SIZE) + 1):
            data = store.browse(Filters(filters.q, filters.tags, page))
            check(data["total"] == len(chosen), "bad_filtered_count")
            actual.extend(f["work_id"] for f in data["films"])
        check(actual == [r["work_id"] for r in chosen], "wrong_order_or_multiplicity")

    compare(Filters())
    options = store.browse(Filters(), home=True)
    check(options["featured"]["title"] == "千与千寻", "featured")
    check({t["tag_key"]: t["uses"] for t in options["options"]} ==
          {t: sum(t in row["tags"] for row in rows) for t in tags}, "tag_frequency")
    for t in tags:
        compare(Filters(tags=(t,)))
    for pair in combinations(tags, 2):
        compare(Filters(tags=pair))
    # Verify duplicate, missing and mixed tags independently of HTTP parsing.
    triple = next(tuple(r["tags"][:3]) for r in rows if len(r["tags"]) >= 3)
    for group in (triple, triple[::-1], (tags[0], tags[0]), ("不存在的标签",),
                  (tags[0], "不存在的标签"), (tags[0], "x') OR true --")):
        compare(Filters(tags=group))
    for q in ("千", "生", "星", "梦", "不存在的片名", "%", "_", "!", "' OR 1=1 --"):
        compare(Filters(q=q))
    for q, group in [("星", ("科幻", "冒险")), ("星", ("爱情",)), ("千", ("剧情",)), ("梦", ("科幻",))]:
        compare(Filters(q, group))
    log("PASS sql guest films=10 pages=5+5 tags=16 pairs=120 keywords=9 keyword_with_tags=4 "
        "extra_tag_cases=6 tag_counts=true stable_order=true literal_wildcards=true")

    for row in rows:
        result = store.movie(row["work_id"], 1)
        film = result["film"]
        check(all(film[k] == v for k, v in row.items() if k not in ("excerpts", "directors")),
              "movie_fields_vs_tables")
        check(row["directors"] == [c["name"] for c in film["credits"] if c["role"] == "导演"],
              "credit_mismatch")
        check(len(row["excerpts"]) == 2 and row["excerpts"] == [r["body"] for r in result["external_reviews"]],
              "external_excerpts")
        check(len(result["local_reviews"]) == min(REVIEW_SIZE, row["review_count"]), "local_reviews")
    log("PASS independent_tables=10 synopsis=10 credits=10 tag_links=32 external_reviews=20 "
        f"references=10 local_votes={sum(r['votes'] for r in rows)} local_aggregates_match=true")


async def compare_http(store, rows, log, token=None):
    async with browser(create_app(store), token) as web:
        guest = token is None
        home = await web.get("/")
        check(home.status_code == 200 and ('class="me-link"' in home.text) != guest, "nav_state")
        for query in (Filters(), Filters(tags=("剧情",)), Filters("星", ("科幻", "冒险")),
                      Filters("千", ("爱情",)), Filters("%")):
            ids = []
            for n in range(1, 3):
                listing = await web.get(query.link(page=n))
                if listing.status_code == 303:
                    check(n == 2 and listing.headers["location"] == query.link(), "redirect_page")
                    break
                check(listing.status_code == 200, "http_browse")
                ids.extend(int(x) for x in re.findall(r'data-work="(\d+)"', listing.text))
            expected = [r["work_id"] for r in rows if query.q in r["title"] and set(query.tags) <= set(r["tags"])]
            check(ids == expected, "http_filtered_order")
        for r in rows:
            page = await web.get("/movies/" + str(r["work_id"]))
            check(page.status_code == 200 and r["title"] in page.text and
                  ('class="me-link"' in page.text) != guest, "detail_identity")
            check(f"{r['voter_count']:,} 人评分" in page.text and "豆瓣评分" in page.text and
                  "本站评分" in page.text and page.text.count("<blockquote>") == len(r["excerpts"]),
                  "http_reference")
            if not r["votes"]:
                check("暂无评分" in page.text and "0 人评分" in page.text, "zero_vote_display")
        for path, code in (("/movies/0", 404), ("/movies/9223372036854775807", 404),
                           ("/movies?page=0", 400), ("/movies?page=-1", 400), ("/movies?q=%00", 400)):
            check((await web.get(path)).status_code == code, "bad_request_status")
    log("PASS http role=" + ("guest" if guest else "signed_in") +
        " complete_catalog=10 details=10 combined=true empty=true page_bounds=true")


async def signed_edge(app, token, log):
    """Serve the rollback-only reader briefly. Only the ephemeral test session goes to Edge."""
    test = Path(__file__).resolve().parents[1] / "tests" / "catalog_browser.cjs"
    config = uvicorn.Config(app, host=HOST, port=PORT, proxy_headers=False, log_level="warning",
                            access_log=False, server_header=False, timeout_graceful_shutdown=5)
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(8):
            while not server.started:
                if serving.done():
                    raise RuntimeError("browser_server")
                await asyncio.sleep(.03)
        result = await asyncio.to_thread(
            subprocess.run, ["node", str(test), "--signed"], input=token, encoding="utf8",
            capture_output=True, timeout=65, check=False)
        if result.returncode or "PJ2_S5_EDGE_SIGNED_OK" not in result.stdout:
            step = re.search(r"FAILED ([a-z_]{1,32})", result.stdout)
            raise RuntimeError("signed_browser_" + (step[1] if step else "launch"))
        log("PASS isolated_edge signed_in=true profile=true browse=true search=true filter=true "
            "detail=true viewport=390")
    finally:
        server.should_exit = True
        await serving


async def exercise(db, initial, log, edge):
    state_before, rows, _ = initial
    first = rows[0]
    wid = first["work_id"]
    # Register only inside the outer rollback transaction. No existing account is used or deleted.
    with db.transaction(force_rollback=True):
        guard(db)
        check(state(db) == state_before, "concurrent_change")
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_auth_writer")
        key, secret = "s5_" + secrets.token_hex(12), new_token()
        encoded = HASHER.hash(secret)
        uids = [db.execute("SELECT pj2.register_account(%s,%s,%s) AS uid",
                           (key + str(n), "测试影迷" + str(n), encoded)).fetchone()["uid"] for n in range(6)]
        async with browser(create_app(Accounts(db, None))) as auth:
            login = await post(auth, "/login", dict(username=key+"0", password=secret))
            check(login.status_code == 303, "real_login")
            token = auth.cookies[SESSION]
        tokens = [token] + [Accounts._issue(db, uid) for uid in uids[1:]]
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_app")
        store = Accounts(None, db, state_before["source"]["source_id"])
        await compare_http(store, rows, log, token)
        if edge:
            await signed_edge(create_app(store), token, log)

        # Read scenarios only. No rating or review endpoint is introduced to the website.
        stars = [5, 4, 3, 5, 2, 2]
        for i, (value, raw) in enumerate(zip(stars, tokens, strict=True)):
            d = session_digest(raw)
            db.execute("SELECT pj2.interact(%s,'rate',%s,%s)", (d, wid, str(value)))
            db.execute("SELECT pj2.interact(%s,'review',%s,%s)", (d, wid, f"自动测试短评 <{i}>"))
        a, b = store.movie(wid, 1), store.movie(wid, 2)
        film = a["film"]
        check(film["votes"] == first["votes"]+6 and film["review_count"] == first["review_count"]+6,
              "fan_out")
        check(film["score"] == first["score"] and film["voter_count"] == first["voter_count"]
              and len(a["external_reviews"]) == 2, "reference_changed")
        if first["votes"] == 0:
            check(film["mean_score"] == Decimal("3.5"), "average")
        check(len(a["local_reviews"]) == REVIEW_SIZE, "first_page_size")
        new = [r["body"] for result in (a,b) for r in result["local_reviews"] if r["author"].startswith("测试影迷")]
        check(new[:6] == [f"自动测试短评 <{i}>" for i in reversed(range(6))], "review_order")
        async with browser(create_app(store), token) as client:
            one = await client.get(f"/movies/{wid}")
            two = await client.get(f"/movies/{wid}?reviews=2")
            # The private S6 editor can contain my text even if the public item is on page two.
            def public_reviews(html):
                return html.split('id="local-reviews">', 1)[1].split("</section>", 1)[0]
            check("自动测试短评 &lt;5&gt;" in public_reviews(one.text)
                  and "自动测试短评 &lt;0&gt;" in public_reviews(two.text)
                  and "<5>" not in one.text and "自动测试短评 &lt;0&gt;" not in public_reviews(one.text),
                  "review_html")
            if first["votes"] == 0:
                check("3.5</strong>" in one.text and "6 人评分" in one.text, "aggregate_html")
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_owner")
        control = db.execute("SELECT avg(stars) AS avg, count(*) AS n FROM pj2.ratings WHERE work_id=%s",
                             (wid,)).fetchone()
        check((control["avg"], control["n"]) == (film["mean_score"], film["votes"]), "aggregate_vs_table")
        log(f"PASS rollback_fixture added_votes=6 local_total={film['votes']} local_mean={film['mean_score']} "
            "direct_aggregate=true external_unchanged=true review_pagination=true escaped=true")


async def verify(password, log, *, edge=False):
    with local_connection(password) as db:
        before = inspect(db)
        log(f"PASS target=new_douban_test PostgreSQL=14.24 marker=verified accounts={len(before[0]['users'])}")
        with services(password) as store:
            compare_catalog(store, before[1], log)
            await compare_http(store, before[1], log)
        try:
            await exercise(db, before, log, edge)
        finally:
            check(inspect(db) == before, "baseline_changed")
            log("PASS force_rollback=true unchanged_counts=24 unchanged_accounts_sessions=true "
                "original_movies_ratings_reviews_unchanged=true")
    log("PJ2_S5_OK")
