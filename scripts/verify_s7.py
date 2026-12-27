"""S7 verification against the marked PostgreSQL database, never a demo or other course DB."""
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import re
import socket
import subprocess

import uvicorn

from app import community
from app.accounts import Accounts
from app.main import HOST, create_app
from app.security import session_digest
from .movie_db import guard as guard_owner
from .s4_db import guard, local_connection, services
from .verify_s4 import browser, check
from .verify_s5 import inspect
from .verify_s6 import fixtures, owner, reject, versions


def baseline(db):
    original = inspect(db)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        guard(db)
        social = db.execute("""
            SELECT tableoid,ctid,xmin FROM pj2.collections
            UNION ALL SELECT tableoid,ctid,xmin FROM pj2.collection_items
            UNION ALL SELECT tableoid,ctid,xmin FROM pj2.review_likes
            UNION ALL SELECT tableoid,ctid,xmin FROM pj2.follows ORDER BY 1,2""").fetchall()
        return original, versions(db), social


@contextmanager
def denied(code):
    try:
        yield
    except community.Problem as exc:
        check(exc.code == code, "wrong_community_error")
        return
    raise RuntimeError("forbidden_operation_succeeded")


def proof(page, path):
    form = re.search(r'<form [^>]*action="' + re.escape(path) + r'"[^>]*>(.*?)</form>', page.text, re.S)
    check(page.status_code == 200 and form, "form_missing")
    match = re.search(r'name="csrf" value="([a-f0-9]{64})"', form[1])
    check(match, "proof_missing")
    return match[1]


async def compete(web, path, form):
    results = await asyncio.gather(*(web.post(path, data=form) for _ in range(2)))
    check(sorted(r.status_code for r in results) == [303,409], "concurrent_http")
    return next(r for r in results if r.status_code == 303)


def rules(db, uid, wid, cid, rid, log):
    # All mutations target temporary rows inside savepoints.
    bad = -9223372036854775707
    reject(db,"42501","SELECT owner_id FROM pj2.collections LIMIT 1")
    reject(db,"42501","SELECT user_id FROM pj2.review_likes LIMIT 1")
    reject(db,"42501","UPDATE pj2.collections SET name='测试' WHERE collection_id=%s",(cid,))
    with owner(db):
        reject(db,"23514","INSERT INTO pj2.follows VALUES(%s,%s)",(uid,uid),"ck_follows_different")
        reject(db,"23514","INSERT INTO pj2.review_likes(review_id,user_id) VALUES(%s,%s)",
               (rid,uid),"tr_review_likes_guard")
        reject(db,"23503","INSERT INTO pj2.review_likes(review_id,user_id) VALUES(%s,%s)",
               (bad,uid),"fk_review_likes_review_id")
        reject(db,"23503","INSERT INTO pj2.collection_items(collection_id,work_id) VALUES(%s,%s)",
               (bad,wid),"fk_collection_items_collection_id")
        reject(db,"23503","INSERT INTO pj2.collection_items(collection_id,work_id) VALUES(%s,%s)",
               (cid,bad),"fk_collection_items_work_id")
        reject(db,"23503","INSERT INTO pj2.follows(follower_id,followee_id) VALUES(%s,%s)",
               (uid,bad),"fk_follows_followee_id")
        reject(db,"23514","UPDATE pj2.collections SET name='' WHERE collection_id=%s",
               (cid,),"ck_collections_name")
    log("PASS database blocked_base_access=42501 self_follow_and_self_like=23514 "
        "foreign_keys=4 SQLSTATE=23503 invalid_collection_name=23514")


async def collections(db, store, a, b, guest, digests, users, movies, log):
    one, two = movies[:2]
    da, dbb = digests[:2]
    create = "/collections"
    data = dict(name="测试豆列", description="最初的简介", csrf=proof(await a.get(create), create))
    check((await guest.post(create,data=data)).status_code == 401, "guest_create")
    result = await a.post(create, data=data)
    check(result.status_code == 303, "create")
    path = result.headers["location"].partition("?")[0]
    cid = int(path.split("/")[-1])
    old = store.social(da, "collection", cid)
    check(old["owner"] and not old["entries"], "new_collection")
    edit = path + "/edit"
    fields = dict(name="电影与记忆",description="公开 <简介>",csrf=proof(await a.get(path),edit))
    check((await b.post(edit,data=fields)).status_code == 403, "actor_csrf")
    check((await a.post(edit,data=fields|dict(owner_id="1"))).status_code == 400,"actor_spoof")
    check((await a.post(edit,data=fields)).status_code == 303,"edit")
    now = store.social(dbb, "collection", cid)
    check(not now["owner"] and now["collection"]["created_at"] == old["collection"]["created_at"]
          and now["collection"]["name"]==fields["name"],"collection_identity")
    check("公开 &lt;简介&gt;" in (await guest.get(path)).text, "guest_public_collection")
    check("电影与记忆" in (await b.get(f"/people/{users[0]}")).text,"public_profile_list")
    check("电影与记忆" in (await a.get("/me?tab=lists")).text,"owner_profile_list")
    add = path + "/items"
    form = dict(movie=str(one), reason="",csrf=proof(await a.get(path),add))
    await compete(a, add, form)
    reject(db,"23505","SELECT pj2.collection_item(%s,%s,%s,'add',NULL)",
           (da,cid,one),"pk_collection_items")
    check(store.social(da,"collection",cid)["entries"][0]["reason"] is None,"nullable_reason")
    details = f"/movies/{two}"
    save = details + "/collections"
    form = dict(collection=str(cid), reason="推荐第二部",csrf=proof(await a.get(details),save))
    check((await a.post(save,data=form)).status_code == 303,"save_from_movie")
    private = store.social(da,"collection",cid)
    check([m["work_id"] for m in private["entries"]]==[one,two],"add_order")
    check(all(o["work_id"] not in {one,two} for o in private["options"]), "exclude_existing")
    reason = f"{add}/{one}/edit"
    form = dict(reason="新推荐语",csrf=proof(await a.get(path),reason))
    check((await a.post(reason,data=form)).status_code == 303, "edit_reason")
    check("新推荐语" in (await b.get(path)).text, "reason_public")
    check((await a.post(reason,data=form|{"reason":" "})).status_code == 303, "clear_reason")
    check(store.social(da,"collection",cid)["entries"][0]["reason"] is None,"empty_reason_null")
    for kind, payload in (("edit",fields),("delete",{"confirm":"yes"}),("add",{"movie":str(one)}),
                          ("remove",{}),("reason",{"reason":"不应生效"})):
        with denied(403):
            store.social_change(dbb,kind,dict(cid=cid,movie=one),payload)
    # An invalid first film must roll back the new collection as well.
    with denied(404):
        store.social_change(da,"start",dict(movie=9223372036854775807),dict(name="不应残留",description="失败回滚",reason=""))
    check(len(store.profile(da)[2])==1, "create_item_atomic")
    rem = f"{add}/{one}/remove"
    check((await a.post(rem,data=dict(csrf=proof(await a.get(path),rem)))).status_code == 303,"remove_item")
    check(len(store.social(da,"collection",cid)["entries"])==1,"remove_one")
    store.change(da, one, "review", "测试本人短评")
    rid = store.movie(one,1,da)["person"]["review_id"]
    rules(db,users[0],one,cid,rid,log)
    delete = path + "/delete"
    check((await a.post(delete,data=dict(csrf=proof(await a.get(path),delete),confirm="yes"))).status_code==303,
          "list_delete")
    check((await guest.get(path)).status_code == 404, "deleted_list")
    with owner(db):
        check(not db.execute("SELECT FROM pj2.collection_items WHERE collection_id=%s",(cid,)).fetchall(),
              "orphaned_items")
        check(db.execute("SELECT count(*) AS n FROM pj2.works WHERE work_id=ANY(%s::bigint[])",
                         ([one,two],)).fetchone()["n"]==2,"movies_retained")
    log("PASS lists create_edit_same_id_time=true add_two=true null_reason_edit_clear=true remove=true "
        "public_access=true cross_account=5_denied atomic_failure=true cascade_items_only=true")
    return rid


async def reactions(db,store,a,b,guest,digests,wid,rid,log):
    da, dbb, dc = digests[:3]
    ids = dict(movie=wid, review=rid)
    values = dict(op="like", via="movie")
    with denied(403):
        store.social_change(da,"react",ids,values)
    with denied(404):
        store.social_change(dbb,"react",dict(movie=9223372036854775807,review=rid),values)
    with denied(404):
        store.social_change(dbb,"react",dict(movie=wid,review=9223372036854775807),values)
    page = f"/movies/{wid}"
    path = f"{page}/reviews/{rid}/like"
    other = await b.get(page)
    check('class="like-form"' not in other.text.split('class="reviews external">')[-1], "external_controls")
    check((await b.post(page+"/external/1/like",data=values)).status_code==404,"external_route")
    data = values | dict(csrf=proof(other,path))
    await compete(b,path,data)
    reject(db,"23505","SELECT pj2.interact(%s,'like',%s,NULL)",(dbb,rid),"pk_review_likes")
    store.social_change(dc,"react",ids,values)
    check(store.reactions(da,[rid])[str(rid)] == {"total":2,"liked":False},"author_like_state")
    check(store.reactions(dbb,[rid])[str(rid)] == {"total":2,"liked":True},"other_like_state")
    check((await guest.get(f"/reviews/likes?id={rid}")).json()[str(rid)]["total"]==2,"guest_like_total")
    store.change(da,wid,"edit","短评修改，点赞保留")
    check(store.reactions(dc,[rid])[str(rid)]["total"]==2,"like_retention")
    response = await b.post(path,data=data|dict(op="unlike"),headers={"Accept":"application/json"})
    check(response.json()[str(rid)] == {"total":1,"liked":False}, "cancel_own_like")
    check((await b.post(path,data=data|dict(op="unlike"))).status_code==409, "repeat_unlike")
    store.change(da,wid,"erase","")
    with owner(db):
        check(not db.execute("SELECT FROM pj2.review_likes WHERE review_id=%s",(rid,)).fetchall(),"orphan_likes")
    check(not store.reactions(dbb,[rid]),"removed_likes")
    log("PASS likes totals=0,1,2,1 self_denied=true no_external_route=true edited_likes_kept=true "
        "unlike_owned=true review_delete_cascade=true")


async def follows(db,store,a,b,digests,users,movies,log):
    da, dbb, dc, dd = digests[:4]
    u,v,w,x = users[:4]
    one, two = movies[:2]
    with denied(403):
        store.social_change(da,"connect",dict(member=u),dict(op="follow",via="user"))
    check(not store.social(da,"feed")["events"], "new_feed")
    store.change(dbb,one,"rate","5")
    store.change(dc,two,"review","丙先发表")
    store.change(dbb,two,"review","乙的短评")
    store.change(dd,one,"rate","3")
    path = f"/people/{v}/follow"
    form = dict(op="follow",via="user",csrf=proof(await a.get(f"/people/{v}"),path))
    await compete(a,path,form)
    reject(db,"23505","SELECT pj2.set_follow(%s,%s,true)",(da,v),"pk_follows")
    store.social_change(da,"connect",dict(member=w),dict(op="follow",via="people"))
    store.social_change(dbb,"connect",dict(member=u),dict(op="follow",via="people"))
    check(store.social(da,"following")["following"]=={v,w}, "following")
    check(store.social(da,"followers")["followers"]=={v}, "followers")
    check(store.social(dbb,"followers")["followers"]=={u}, "other_followers")
    check("测试影迷甲" in (await b.get("/followers")).text,"followers_html")
    check("测试影迷丙" in (await a.get("/following")).text,"following_html")

    def feed_matches():
        data = store.social(da,"feed")["events"]
        keys = ("user_id","work_id","created_at","kind","event_id","stars","body")
        with owner(db):
            truth = db.execute("""
                SELECT t.* FROM pj2.follows f
                JOIN (
                    SELECT user_id, work_id, created_at, 'review'::text AS kind,
                           review_id AS event_id, NULL::numeric AS stars, body FROM pj2.reviews
                    UNION ALL
                    SELECT user_id, work_id, created_at, 'rating', rating_id, stars,NULL FROM pj2.ratings
                ) t ON t.user_id=f.followee_id
                WHERE f.follower_id=%s ORDER BY t.created_at DESC, t.kind DESC, t.event_id DESC
                LIMIT 30""",(u,)).fetchall()
        check([{k:event[k] for k in keys} for event in data] == truth,"direct_feed_order")
        return data

    before=feed_matches()
    check([(e["user_id"],e["kind"]) for e in before]==[(v,"review"),(w,"review"),(v,"rating")],
          "initial_feed")
    store.change(dbb,one,"rerate","2")
    store.change(dc,two,"edit","丙后修改")
    after=feed_matches()
    timeline=lambda rows:[(r["kind"],r["event_id"],r["created_at"]) for r in rows]
    check(timeline(before)==timeline(after) and after[2]["stars"]==2 and after[1]["body"]=="丙后修改",
          "edited_time")
    html=(await a.get("/feed")).text
    check(re.findall(r'data-event="([a-z]+-\d+)"',html)==[f"{r['kind']}-{r['event_id']}" for r in after],
          "feed_html")
    store.change(dbb,two,"erase","")
    check(len(feed_matches())==2,"feed_erase")
    store.change(dbb,one,"unrate","")
    check(len(feed_matches())==1,"feed_unrate")
    store.change(dbb,one,"rate","4")
    check(len(feed_matches())==2,"feed_republish")
    check((await a.post(path,data=form|dict(op="unfollow"))).status_code==303, "unfollow")
    check([r["user_id"] for r in feed_matches()]==[w] and not store.social(dbb,"followers")["followers"],
          "unfollow_removed")
    check(store.social(da,"followers")["followers"]=={v}, "reverse_kept")
    store.social_change(da,"connect",dict(member=x),dict(op="follow",via="people"))
    for d, first in ((dc,False),(dd,True)):
        for movie in movies:
            if not first or movie != one:
                store.change(d,movie,"rate","3")
            if first or movie != two:
                store.change(d,movie,"review","时间线边界验收")
    check(len(feed_matches())==30, "recent_limit")
    log("PASS follows mutual_and_directional=true self_denied=true followers=true feed=30_of_40 "
        "original_time_and_order=true edits_in_place=true delete_unfollow_removed=true independent_sql=true")
    log("PASS concurrent_http=items_likes_follows response_each=303,409 database_each=23505")


async def web_test(store,tokens,users,rows,log,shots,*,journey=False):
    script = Path(__file__).resolve().parents[1] / "tests" / "community_browser.cjs"
    with socket.socket() as sock:
        sock.bind((HOST,0))
        port=sock.getsockname()[1]
        cfg=uvicorn.Config(create_app(store,port=port),host=HOST,port=port,
                           proxy_headers=False,log_level="warning",access_log=False,
                           server_header=False,timeout_graceful_shutdown=5)
        server=uvicorn.Server(cfg)
        task=asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    if task.done():
                        raise RuntimeError("edge_server")
                    await asyncio.sleep(.03)
            payload=json.dumps(dict(port=port,tokens=tokens[:2],users=users[:2],journey=journey,
                                    movies=[r["work_id"] for r in rows[:2]],shots=shots))
            result=await asyncio.to_thread(subprocess.run,["node",str(script)],input=payload,
                                           encoding="utf8",capture_output=True,timeout=120,check=False)
            for line in result.stdout.splitlines():
                if re.fullmatch(r"(PASS|SHOTS|FAILED) [a-zA-Z0-9_=., -]{1,180}",line):
                    log(line)
            marker = "PJ2_S8_EDGE_OK" if journey else "PJ2_S7_EDGE_OK"
            if result.returncode or marker not in result.stdout:
                raise RuntimeError("edge_failed")
        finally:
            server.should_exit=True
            await task


async def exercise(db, store, observer, users, tokens, rows, log, edge, shots):
    movies=[r["work_id"] for r in rows]
    digests=[session_digest(t) for t in tokens]
    with db.transaction(force_rollback=True):
        app=create_app(store)
        async with browser(app,tokens[0]) as a, browser(app,tokens[1]) as b, browser(app) as guest:
            rid=await collections(db,store,a,b,guest,digests,users,movies,log)
            await reactions(db,store,a,b,guest,digests,movies[0],rid,log)
            await follows(db,store,a,b,digests,users,movies,log)
            with denied(404):
                observer.social(None,"user",users[0])
            check(observer.movie(movies[0],1)["film"]["votes"] == rows[0]["votes"],"dirty_read")
    if edge:
        store.change(digests[1],movies[0],"review","测试影迷乙的观影笔记")
        store.change(digests[1],movies[1],"rate","4")
        await web_test(store,tokens,users,rows,log,shots)
        check(not store.social(digests[0],"feed")["events"],"unexpected_follow")
        check(not store.profile(digests[0])[2],"unexpected_collection")


async def verify(password, log, *, edge=False, shots=False, concurrent=False):
    with local_connection(password) as db, services(password) as observer:
        before=baseline(db)
        state, rows, _ = before[0]
        log(f"PASS new_douban_test marker=true PostgreSQL=14.24 accounts={len(state['users'])} movies={len(rows)}")
        try:
            with db.transaction(force_rollback=True):
                guard(db)
                guard_owner(db)
                users,tokens=fixtures(db)
                store=Accounts(None,db,state["source"]["source_id"])
                await exercise(db,store,observer,users,tokens,rows,log,edge,shots)
        finally:
            check(baseline(db)==before,"rollback_drift")
            log("PASS rollback=true unchanged_counts=24 users_sessions_versions=true "
                "movies_and_original_status_ratings_reviews_likes_lists_follows=true")
        if concurrent:
            from .s7_concurrency import verify_writers
            verify_writers(password,rows[0]["work_id"],log)
            check(baseline(db)==before,"concurrency_drift")
            log("PASS after_two_writers original_snapshot_unchanged=true")
    log("PJ2_S7_OK")
