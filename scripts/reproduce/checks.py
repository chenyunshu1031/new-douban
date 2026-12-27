"""Exercise the portable release. This module is only used for a freshly imported S10 DB."""
import asyncio
import secrets

import httpx
import uvicorn

from app.main import create_app
from app.security import SESSION, session_digest
from ..movie_io import require
from ..verify_s4 import browser, post
from ..verify_s5 import inspect, compare_catalog, compare_http
from ..verify_s6 import fixtures, constraints, interactions, owner
from ..verify_s7 import exercise
from ..verify_s8 import RollbackAccounts
from .cluster import DB, HOST
from .install import audit


async def signup(db, store):
    name = "pj2_check_" + secrets.token_hex(8)
    secret = secrets.token_urlsafe(24)
    app = create_app(store)
    form = dict(username=name, nickname="复现测试", password=secret, confirm=secret)
    async with browser(app) as web:
        require((await post(web, "/register", form)).status_code == 303, "registration")
        require((await web.get("/me")).status_code == 200, "profile")
        with owner(db):
            row = db.execute("""SELECT password_hash LIKE '$argon2id$%%' AS ok,
                      octet_length(token_digest) AS size FROM pj2.users JOIN pj2.sessions USING(user_id)
                      WHERE username_key=%s""", (name,)).fetchone()
            require(row == dict(ok=True, size=32), "credential storage")
        require((await post(web, "/logout", {"scope":"current"})).status_code == 303
                and SESSION not in web.cookies, "logout")
        require((await post(web, "/register", form)).status_code == 409, "duplicate account")
        wrong = await post(web, "/login", dict(username=name,password=secrets.token_urlsafe(24)))
        require(wrong.status_code == 401 and SESSION not in web.cookies, "wrong password")
        correct = await post(web, "/login", dict(username=name.upper(),password=secret))
        require(correct.status_code == 303 and (await web.get("/me")).status_code == 200, "login")
    print("PASS T2 register=303 profile=200 logout=303 duplicate=409 wrong=401 login=303 "
          "argon2id=true digest_bytes=32")


async def seven(cluster, db, observer):
    before = inspect(db, check_target=cluster.guard)
    state, rows, _ = before
    require(not state["users"] and not state["counts"]["sessions"], "not an empty user store")
    with db.transaction(force_rollback=True):
        audit(cluster, db)
        users, tokens = fixtures(db)
        store = RollbackAccounts(db, state["source"]["source_id"], database=DB)
        with db.transaction(force_rollback=True):
            await signup(db, store)
        compare_catalog(store, rows, print)
        await compare_http(store, rows, print)
        await compare_http(store, rows, print, tokens[0])
        print("PASS T3 combined filters, keyword, guest, signed-in")
        constraints(db, rows[0]["work_id"], users[0], session_digest(tokens[0]), print)
        with db.transaction(force_rollback=True):
            await interactions(db, store, observer, rows, tokens, print)
        print("PASS T4 T6 rating and review CRUD, mean, count, five buckets")
        await exercise(db, store, observer, users, tokens, rows, print, False, False)
        print("PASS T5 T7 constraints, lists, likes, follows, feed")
    require(inspect(db, check_target=cluster.guard) == before, "rollback mismatch")
    print("PASS rollback=24_tables users=0 sessions=0 local_ratings=0 local_reviews=0 movies=10")


def server(store, port):
    return uvicorn.Server(uvicorn.Config(create_app(store, port=port), host=HOST, port=port,
                          access_log=False, proxy_headers=False, server_header=False, log_level="warning"))


async def live(store, port):
    http = server(store, port)
    task = asyncio.create_task(http.serve())
    try:
        async with asyncio.timeout(15):
            while not http.started:
                require(not task.done(), "uvicorn startup failed")
                await asyncio.sleep(0.03)
        async with httpx.AsyncClient(base_url=f"http://{HOST}:{port}",trust_env=False) as web:
            for route, expected in [("/", "新豆瓣"), ("/movies", "肖申克的救赎"),
                                    ("/movies?q=星&tag=科幻&tag=冒险", "星际穿越"), ("/login","登录")]:
                response = await web.get(route)
                require(response.status_code==200 and expected in response.text, "HTTP read " + route)
            wrong = await web.get("/", headers={"Host":"example.invalid"})
            require(wrong.status_code == 400, "foreign Host accepted")
            response = await web.post("/login",headers={"Origin":"http://example.invalid"})
            require(response.status_code==403,"foreign Origin accepted")
            web.headers["Origin"] = f"http://{HOST}:{port}"
            invalid = await post(web, "/login", dict(username="absent_s10",password=secrets.token_urlsafe(24)))
            require(invalid.status_code==401 and SESSION not in web.cookies, "live login check")
            print(f"PASS TCP {HOST}:{port} home=200 catalog=200 combined=200 login=200 "
                  f"foreign_host={wrong.status_code} foreign_origin=403 valid_origin_bad_login=401")
    finally:
        http.should_exit = True
        await task
