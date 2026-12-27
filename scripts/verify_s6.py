"""S6 assertions for the marked course DB. Test identities and writes never commit."""
import asyncio
from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import re
import secrets
import socket
import subprocess

import psycopg
import uvicorn

from app.accounts import Accounts, InvalidSession
from app.main import HOST, create_app
from app.security import HASHER, new_token, session_digest
from .movie_db import guard as guard_owner
from .s4_db import guard, local_connection, services
from .verify_s4 import browser, check
from .verify_s5 import inspect


def versions(db):
    # Reconcile existing rows without copying their authors, contents or credentials into logs.
    return db.execute("""
        SELECT tableoid, ctid, xmin FROM pj2.ratings
        UNION ALL SELECT tableoid, ctid, xmin FROM pj2.reviews
        UNION ALL SELECT tableoid, ctid, xmin FROM pj2.user_work_status
        ORDER BY 1,2""").fetchall()


@contextmanager
def owner(db):
    # Restore pj2_app even on an intentionally rejected statement.
    with db.transaction(force_rollback=True):
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_owner")
        yield


def reject(db, code, statement, args=(), constraint=None):
    try:
        with db.transaction(force_rollback=True):
            db.execute(statement, args)
    except psycopg.Error as exc:
        check(exc.sqlstate == code, "wrong_rejection")
        if constraint:
            check(exc.diag.constraint_name == constraint, "wrong_constraint")
        return
    raise RuntimeError("invalid_write_accepted")


def fixtures(db):
    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_auth_writer")
    secret = HASHER.hash(new_token())
    users, tokens = [], []
    for n in range(5):
        uid = db.execute("SELECT pj2.register_account(%s,%s,%s) AS uid",
                         ("s6_" + secrets.token_hex(16), "测试影迷" + "甲乙丙丁戊"[n], secret)).fetchone()["uid"]
        users.append(uid)
        tokens.append(Accounts._issue(db, uid))
    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_app")
    return users, tokens


def constraints(db, wid, uid, digest, log):
    reject(db, "42501", "SELECT stars FROM pj2.ratings LIMIT 1")
    reject(db, "42501", "DELETE FROM pj2.reviews WHERE user_id=%s AND work_id=%s", (uid, wid))
    for wrong in ("0", "6", "-1", "2.5", "０", "NaN", " 4", None):
        reject(db, "23514", "SELECT pj2.interact(%s, 'rate', %s, %s)", (digest, wid, wrong))
    reject(db, "23514", "SELECT pj2.set_status(%s,%s,'unknown')", (digest, wid),
           "ck_user_work_status_status")
    with owner(db):
        for wrong in (0, 6, Decimal("2.5")):
            reject(db, "23514", "INSERT INTO pj2.ratings(user_id,work_id,stars) VALUES(%s,%s,%s)",
                   (uid, wid, wrong), "ck_ratings_stars")
        for body in ("   ", "字"*4001):
            reject(db, "23514", "INSERT INTO pj2.reviews(user_id,work_id,body) VALUES(%s,%s,%s)",
                   (uid, wid, body), "ck_reviews_body")
    log("PASS grants direct_table_read_write_denied=42501 invalid_function_stars=8 "
        "CHECK=23514 ck_ratings_stars=3 ck_reviews_body=2 invalid_status=true")


def tallies(db, wid):
    with owner(db):
        counts = db.execute("""
            SELECT stars::integer AS k,count(*) AS n FROM pj2.ratings
            WHERE work_id=%s GROUP BY stars""", (wid,)).fetchall()
        totals = db.execute("""
            SELECT count(*) AS votes,avg(stars) AS mean_score FROM pj2.ratings WHERE work_id=%s
            """, (wid,)).fetchone()
    by_star = {row["k"]: row["n"] for row in counts}
    return [by_star.get(k, 0) for k in range(1, 6)], totals


async def stats(db, store, web, original, base, additions, log, stage):
    wid = original["work_id"]
    expected = [base[i-1] + additions.count(i) for i in range(1, 6)]
    count = sum(expected)
    mean = (Decimal(sum(i * n for i, n in enumerate(expected, 1))) / count) if count else None
    raw, aggregate = tallies(db, wid)
    film = store.movie(wid, 1)["film"]
    check(raw == expected == [film[f"s{i}"] for i in range(1, 6)], "histogram")
    check(count == aggregate["votes"] == film["votes"], "vote_count")
    check(aggregate["mean_score"] == film["mean_score"], "mean_vs_table")
    check((mean is None and film["mean_score"] is None) or
          (mean is not None and abs(mean - film["mean_score"]) < Decimal("1e-14")), "mean_vs_hand")
    check((film["score"], film["voter_count"]) == (original["score"], original["voter_count"]), "external")
    response = await web.get(f"/movies/{wid}")
    check(response.status_code == 200, "stats_http")
    site = response.text.split('class="site">', 1)[1].split("</section>", 1)[0]
    rows = re.findall(r'<progress value="(\d+)" max="(\d+)"', site)
    check(rows == [(str(n), str(count or 1)) for n in reversed(expected)], "bars")
    label = str(mean.quantize(Decimal(".1"), rounding=ROUND_HALF_UP)) if count else "暂无评分"
    check(f"{count:,} 人评分" in site and (label + "</strong>" if count else label) in site, "average_html")
    check(f"{original['voter_count']:,} 人评分" in response.text, "external_html")
    log(f"PASS stats {stage} votes={count} mean={aggregate['mean_score']} stars_1_to_5={expected} "
        "hand_table_view_html_match=true external_unchanged=true")


async def board(db, store, web, log, name):
    with owner(db):
        raw = db.execute("""
            SELECT w.work_id FROM pj2.works w JOIN pj2.ratings r USING(work_id)
            WHERE w.state='active' AND w.work_type='movie'
            GROUP BY w.work_id ORDER BY avg(r.stars) DESC,count(*) DESC,w.work_id""").fetchall()
    ids = [row["work_id"] for row in raw]
    page = await web.get("/ranking")
    check(ids == [row["work_id"] for row in store.ranking()]
          == list(map(int, re.findall(r'data-work="(\d+)"', page.text))), "rank_order")
    check(page.status_code == 200 and ("还没有电影上榜" in page.text) == (not ids), "rank_empty")
    log(f"PASS ranking {name} entries={len(ids)} order=avg_desc_votes_desc_id_asc only_local=true")
    return ids


def proof(response):
    result = re.search(r'name="csrf" value="([a-f0-9]{64})"', response.text)
    check(response.status_code == 200 and result, "missing_proof")
    return result[1]


async def interactions(db, store, observer, rows, tokens, log):
    first = rows[0]
    wid = first["work_id"]
    path = f"/movies/{wid}"
    app = create_app(store)
    digests = [session_digest(t) for t in tokens]
    base, _ = tallies(db, wid)
    async with browser(app, tokens[0]) as a, browser(app, tokens[1]) as b, browser(app) as guest:
        form_a, form_b = proof(await a.get(path)), proof(await b.get(path))

        async def post(client, op, value="", code=303, **extra):
            response = await client.post(path + "/activity", data=dict(
                csrf=form_a if client is a else form_b, op=op, value=value, **extra))
            check(response.status_code == code, "http_" + op + "_" + str(response.status_code))
            return response

        def mine(index=0):
            return store.movie(wid, 1, digests[index])["person"]

        await post(guest, "rate", "5", 401)
        await board(db, store, guest, log, "initial")
        for status in ("want", "doing", "done", "done"):
            await post(a, "status", status)
            check(mine()["status"] == status, "status_change")
        await post(a, "status", "unknown", 400)
        await post(a, "review", "  独立短评 <标签>  ")
        check(mine()["stars"] is None and mine()["body"] == "独立短评 <标签>", "review_only")
        await post(a, "review", "重复", 409)
        reject(db, "23505", "SELECT pj2.interact(%s,'review',%s,'重复')",
               (digests[0], wid), "uq_reviews")
        rid = mine()["review_id"]
        await post(a, "edit", "字"*4000)
        check(len(mine()["body"]) == 4000, "long_review")
        for value in ("", "  \n ", "字"*4001):
            await post(a, "edit", value, 400)
        await post(a, "edit", "仅甲的短评 <修改>")
        check(mine()["review_id"] == rid, "edit_preserves_id")
        check("仅甲的短评 &lt;修改&gt;" in (await guest.get(path)).text, "public_review")
        for val in ("0", "6", "1.5", "２", "NaN", " 4", "", "01"):
            await post(a, "rate", val, 400)
        data = dict(op="rate", value="5", csrf=form_a)
        pair = await asyncio.gather(*(a.post(path + "/activity", data=data) for _ in range(2)))
        check(sorted(r.status_code for r in pair) == [303,409], "concurrent_duplicate")
        await post(a, "rate", "1", 409)
        reject(db, "23505", "SELECT pj2.interact(%s,'rate',%s,'1')", (digests[0], wid), "uq_ratings")
        await post(a, "rerate", "0", 400)
        reject(db, "23514", "SELECT pj2.interact(%s,'rerate',%s,'6')", (digests[0], wid))
        check(mine()["stars"] == 5 and mine()["status"] == "done", "invalid_overwrite")
        await stats(db, store, guest, first, base, [5], log, "first")
        log("PASS status=want_doing_done_repeat review_first=true review_edit_same_id=true "
            "max_body=4000 invalid_http_stars=8 duplicates=uq_reviews,uq_ratings SQLSTATE=23505 "
            "simultaneous_http=303,409")
        for op, value in (("rerate","1"), ("unrate",""), ("edit","不应生效"), ("erase","")):
            await post(b, op, value, 403)
        await post(b, "erase", code=400, review_id=str(rid))
        await post(b, "clear", code=400, user_id="1")
        check((await b.post(path + "/activity", data=data)).status_code == 403, "cross_session_csrf")
        check((await a.post(path + "/activity", data=data, headers={"Origin":"https://example.invalid"}))
              .status_code == 403, "origin_check")
        await post(b, "status", "want")
        await post(b, "clear")
        await post(b, "rate", "1")
        check(mine(1)["body"] is None, "rating_only")
        await post(b, "review", "仅乙的短评")
        await post(b, "edit", "乙修改")
        check(mine()["body"] == "仅甲的短评 <修改>" and mine(1)["body"] == "乙修改", "two_authors")
        check(mine()["stars"] == 5 and mine()["status"] == "done", "no_cross_update")
        for tab, text in (("status&state=done","看过"), ("stars","5 星"), ("body","仅甲的短评")):
            page = await a.get("/me?tab=" + tab)
            check(text in page.text and "乙修改" not in page.text, "profile_" + tab[:4])
        check("仅甲的短评" not in (await b.get("/me?user_id=1")).text, "private")
        log("PASS cross_account_no_own_row=403 extra_ids=400 cross_session=403 origin=403 "
            "both_authors_independent=true profile_filters=true guest_write=401")
        await stats(db, store, guest, first, base, [5,1], log, "second")
        for i in (2,3,4):
            store.change(digests[i], wid, "rate", str(i))
        await stats(db, store, guest, first, base, [5,1,2,3,4], log, "all_five")
        await post(a, "rerate", "2")
        await stats(db, store, guest, first, base, [2,1,2,3,4], log, "edited")
        observed = observer.movie(wid, 1)["film"]
        check(observed["votes"] == first["votes"] and observed["review_count"] == first["review_count"],
              "uncommitted_visible")
        try:
            observer.movie(wid, 1, digests[0])
        except InvalidSession:
            pass
        else:
            raise RuntimeError("uncommitted_session_visible")
        await post(a, "clear")
        check(mine()["status"] is None and mine()["stars"] == 2 and mine()["review_id"] == rid, "clear_only")
        await post(a, "unrate")
        check(mine()["stars"] is None and mine()["review_id"] == rid, "unrate_only")
        await stats(db, store, guest, first, base, [1,2,3,4], log, "deleted")
        await post(b, "erase")
        check(mine(1)["stars"] == 1 and mine(1)["body"] is None, "erase_only")
        await post(a, "erase")
        check(mine()["body"] is None and "仅甲的短评" not in (await guest.get(path)).text, "erase")
        for d in digests[1:]:
            store.change(d, wid, "unrate", "")
        await stats(db, store, guest, first, base, [], log, "restored")
        await board(db, store, guest, log, "restored")
        log("PASS status_rating_review_independent=true second_connection_no_dirty_read=true")
        # Same mean, different counts and IDs. Use full averages, including a non-terminating one.
        for row, votes in zip(rows, ([4], [5,3], [4], [5], [2,3,5])):
            for d, n in zip(digests, votes):
                store.change(d, row["work_id"], "rate", str(n))
        order = await board(db, store, guest, log, "ties")
        if not any(row["votes"] for row in rows):
            check(order == [rows[i]["work_id"] for i in (3,1,0,2,4)], "manual_tie_order")
        await post(a, "rerate", "5")
        await board(db, store, guest, log, "after_edit")
        await post(a, "unrate")
        await board(db, store, guest, log, "after_delete")
        try:
            with db.transaction():
                store.change(digests[0], wid, "status", "want")
                store.change(digests[0], wid, "rate", "1")
                db.execute("SELECT pj2.interact(%s,'rate',%s,'9')", (digests[0], wid))
        except psycopg.errors.CheckViolation:
            pass
        else:
            raise RuntimeError("expected_failure")
        check(mine()["status"] is None and mine()["stars"] is None, "rollback_leak")
        log("PASS injected_failure=23514 multi_statement_rollback=true")


async def edge_test(store, token, other, wid, seed, log, shots):
    """Use an ephemeral loopback port. Supply only disposable, uncommitted tokens via stdin."""
    test = Path(__file__).resolve().parents[1] / "tests" / "interactions_browser.cjs"
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        cfg = uvicorn.Config(create_app(store, port=port), host=HOST, port=port,
                             proxy_headers=False, log_level="warning", access_log=False,
                             server_header=False, timeout_graceful_shutdown=5)
        server = uvicorn.Server(cfg)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    if task.done():
                        raise RuntimeError("edge_server")
                    await asyncio.sleep(.03)
            payload = json.dumps(dict(port=port, token=token, other=other, work=wid, seed=seed, shots=shots))
            result = await asyncio.to_thread(subprocess.run, ["node", str(test)], input=payload,
                                             encoding="utf8", capture_output=True, timeout=105, check=False)
            for line in result.stdout.splitlines():
                if re.fullmatch(r"(PASS|SHOTS|FAILED) [a-zA-Z0-9_=., -]{1,165}", line):
                    log(line)
            if result.returncode or "PJ2_S6_EDGE_OK" not in result.stdout:
                raise RuntimeError("edge_failed")
        finally:
            server.should_exit = True
            await task


async def verify(password, log, *, edge=False, shots=False):
    with local_connection(password) as db, services(password) as observer:
        before = inspect(db)
        baseline = versions(db)
        rows = before[1]
        check(len(rows) == 10, "movie_count")
        log(f"PASS target=new_douban_test PostgreSQL=14.24 marker=verified "
            f"movies=10 external_reviews=20 accounts={len(before[0]['users'])}")
        try:
            with db.transaction(force_rollback=True):
                guard(db)
                guard_owner(db)
                users, tokens = fixtures(db)
                store = Accounts(None, db, before[0]["source"]["source_id"])
                first = rows[0]["work_id"]
                constraints(db, first, users[0], session_digest(tokens[0]), log)
                with db.transaction(force_rollback=True):
                    await interactions(db, store, observer, rows, tokens, log)
                if edge:
                    for n, stars in enumerate(("1", "3", "4", "4"), 1):
                        store.change(session_digest(tokens[n]), first, "rate", stars)
                    for idx, stars in ((1, "5"), (2, "4"), (3, "3")):
                        store.change(session_digest(tokens[1]), rows[idx]["work_id"], "rate", stars)
                    seed, _ = tallies(db, first)
                    await edge_test(store, tokens[0], tokens[1], first, seed, log,
                                    shots and not any(row["review_count"] for row in rows))
                    check(tallies(db, first)[0] == seed, "browser_residual_rating")
                    for token in tokens[:2]:
                        current = store.movie(first, 1, session_digest(token))["person"]
                        check(current["status"] is None and current["body"] is None, "browser_residual_record")
        finally:
            check(inspect(db) == before and versions(db) == baseline, "baseline_changed")
            log("PASS force_rollback=true unchanged_counts=24 original_users_sessions=true "
                "original_status_ratings_reviews=true original_movies_and_external_data=true")
    log("PJ2_S6_OK")
