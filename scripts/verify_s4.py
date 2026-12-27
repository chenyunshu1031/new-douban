"""Opt-in S4 HTTP/PG tests. Only the two generated identities may be removed."""
from contextlib import contextmanager
import re
import secrets

import httpx
from argon2 import extract_parameters, Type

from app.accounts import Accounts
from app.main import create_app, ORIGIN
from app.security import LIFETIME, SESSION, new_token, password_matches, session_digest
from .s4_db import guard, local_connection, services


def check(condition, stage):
    if not condition:
        raise RuntimeError(stage)


@contextmanager
def inspect_rows(conn, *, rollback=False):
    with conn.transaction(force_rollback=rollback):
        guard(conn)
        conn.execute("SET LOCAL SESSION AUTHORIZATION pj2_owner")
        yield


def browser(app, token=None):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                               headers={"Origin": ORIGIN})
    if token:
        client.cookies.set(SESSION, token, domain="127.0.0.1", path="/")
    return client


async def post(client, path, data):
    form = await client.get("/me" if path == "/logout" else path)
    check(form.status_code == 200, "form_unavailable")
    proof = re.search(r'name="csrf" value="([a-f0-9]+)"', form.text)
    check(proof, "csrf_missing")
    return await client.post(path, data={**data, "csrf": proof[1]})


async def denied(app, token):
    async with browser(app, token) as client:
        result = await client.get("/me")
        check(result.status_code == 303 and result.headers["location"].startswith("/login")
              and SESSION not in client.cookies, "invalid_session_allowed")


async def verify_records(db, a, b, log):
    wid = -secrets.randbelow(2**50) - 1000
    with inspect_rows(db, rollback=True):
        db.execute("""INSERT INTO pj2.works(work_id,work_type,title,release_value,synopsis)
            OVERRIDING SYSTEM VALUE VALUES(%s,'movie','【合成】观影手记','2026','仅供自动测试')""", (wid,))
        db.execute("INSERT INTO pj2.movie_details(work_id,runtime_min) VALUES(%s,85)", (wid,))
        db.execute("UPDATE pj2.works SET state='active' WHERE work_id=%s", (wid,))
        db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_app")
        digest = session_digest(a)
        db.execute("SELECT pj2.set_status(%s,%s,'done')", (digest, wid))
        db.execute("SELECT pj2.interact(%s,'rate',%s,'4')", (digest, wid))
        db.execute("SELECT pj2.interact(%s,'review',%s,%s)", (digest, wid, "【合成】窗外的光 <片尾>"))
        cid = db.execute("SELECT pj2.create_collection(%s,%s,%s) AS id",
                         (digest, "【合成】周末片单", "自动测试")).fetchone()["id"]
        db.execute("SELECT pj2.collection_item(%s,%s,%s,'add')", (digest, cid, wid))

        # Use this reader only inside the fixture transaction so the sample never commits.
        app = create_app(Accounts(auth=None, reader=db))
        async with browser(app, a) as one, browser(app, b) as two:
            for tab, content in [("status", "看过"), ("stars", "4 星"),
                                 ("body", "窗外的光 &lt;片尾&gt;"), ("lists", "【合成】周末片单")]:
                mine = await one.get(f"/me?tab={tab}")
                other = await two.get(f"/me?tab={tab}&user_id=1")
                check(mine.status_code == other.status_code == 200 and content in mine.text
                      and "【合成】" not in other.text and content not in other.text, "isolation_" + tab)
    with inspect_rows(db):
        check(not db.execute("SELECT 1 FROM pj2.works WHERE work_id=%s", (wid,)).fetchone()
              and not db.execute("SELECT 1 FROM pj2.collections WHERE collection_id=%s",
                                 (cid,)).fetchone(), "fixture_rollback")
    log("PASS profile status/rating/review/collection owner_only=true escaped=true fixtures_rolled_back=true")


def cleanup(db, owned):
    with inspect_rows(db):
        for key, (uid, name) in owned.items():
            check(re.fullmatch(r"s4_auto_[a-f0-9]{24}_[ab]", key), "wrong_fixture_key")
            result = db.execute("""DELETE FROM pj2.users
                WHERE user_id=%s AND username_key=%s AND nickname=%s RETURNING user_id""",
                (uid, key, name)).fetchall()
            check(result == [{"user_id": uid}], "cleanup_identity_mismatch")
        for key, (uid, _) in owned.items():
            check(not db.execute("""SELECT 1 FROM pj2.users WHERE user_id=%s OR username_key=%s
                UNION ALL SELECT 1 FROM pj2.sessions WHERE user_id=%s""",
                (uid, key, uid)).fetchone(), "cleanup_residue")


async def verify(password, log):
    prefix = "s4_auto_" + secrets.token_hex(12)
    keys = [prefix + "_a", prefix + "_b"]
    names = ["测试影迷甲", "测试影迷乙"]
    owned, tokens = {}, []
    pw = new_token()
    with local_connection(password) as db:
        with inspect_rows(db):
            check(not db.execute("SELECT 1 FROM pj2.users WHERE username_key=ANY(%s)",
                                 (keys,)).fetchone(), "fixture_collision")
        try:
            with services(password) as handles:
                app = create_app(handles)
                log("PASS target=new_douban_test PostgreSQL=14.24 marker=verified roles=auth_writer/app")
                for key, name in zip(keys, names, strict=True):
                    async with browser(app) as client:
                        res = await post(client, "/register", dict(username=key, nickname=name,
                                                                   password=pw, confirm=pw))
                        check(res.status_code == 303, "register")
                        with inspect_rows(db):
                            row = db.execute("""SELECT user_id,password_hash FROM pj2.users
                                WHERE username_key=%s AND nickname=%s""", (key, name)).fetchone()
                            check(row, "user_not_persisted")
                            owned[key] = (row["user_id"], name)
                            check(extract_parameters(row["password_hash"]).type == Type.ID and
                                  password_matches(row["password_hash"], pw), "argon2id")
                            token = client.cookies[SESSION]
                            tokens.append(token)
                            sess = db.execute("""SELECT octet_length(token_digest) AS size,
                                expires_at-issued_at AS ttl, revoked_at FROM pj2.sessions
                                WHERE user_id=%s AND token_digest=%s""",
                                (row["user_id"], session_digest(token))).fetchone()
                            check(sess and sess["size"] == 32 and sess["ttl"].total_seconds() == LIFETIME
                                  and sess["revoked_at"] is None, "session_metadata")
                async with browser(app) as client:
                    duplicate = await post(client, "/register", dict(username="Ｓ" + keys[0][1:].upper(),
                                             nickname=names[0], password=pw, confirm=pw))
                    check(duplicate.status_code == 409, "duplicate_key")
                    wrong = await post(client, "/login", dict(username=keys[0], password=new_token()))
                    missing = await post(client, "/login", dict(username=prefix, password=pw))
                    check(wrong.status_code == missing.status_code == 401 and SESSION not in client.cookies,
                          "login_rejection")
                log("PASS two_committed_accounts argon2id=true digest_bytes=32 ttl_hours=8 duplicate=409 wrong=401 unknown=401")

            # New FastAPI app, fresh form secret and new independent database connections.
            with services(password) as fresh:
                app = create_app(fresh)
                async with browser(app, tokens[0]) as a, browser(app) as second:
                    page = await a.get("/me")
                    check(page.status_code == 200 and names[0] in page.text, "restart_lost_session")
                    result = await post(second, "/login", dict(username=keys[0].upper(), password=pw))
                    check(result.status_code == 303 and second.cookies[SESSION] != tokens[0], "new_session")
                    other_token = second.cookies[SESSION]
                    log("PASS app_recreated database_reconnected old_cookie_accepted=true new_token=true")
                    await verify_records(db, tokens[0], tokens[1], log)
                    forged = await a.post("/logout", data={"scope":"all","csrf":"forged"})
                    check(forged.status_code == 403, "csrf")
                    check((await post(a, "/logout", {"scope":"current"})).status_code == 303
                          and SESSION not in a.cookies, "logout")
                    await denied(app, tokens[0])
                    check((await second.get("/me")).status_code == 200, "second_device_revoked")
                    check((await post(a, "/login", dict(username=keys[0], password=pw))).status_code == 303,
                          "relogin")
                    newest = a.cookies[SESSION]
                    check((await post(second, "/logout", {"scope":"all"})).status_code == 303, "logout_all")
                    await denied(app, newest)
                    await denied(app, other_token)
                    await denied(app, new_token())
                    log("PASS csrf=403 logout=current other_device_active=true logout_all=revoked forged_cookie=denied")

                expired = new_token()
                with db.transaction():
                    guard(db)
                    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_auth_writer")
                    db.execute("SELECT pj2.issue_session(%s,%s,statement_timestamp()+interval '1 microsecond')",
                               (owned[keys[1]][0], session_digest(expired)))
                await denied(app, expired)
                async with browser(app, tokens[1]) as b:
                    check((await b.get("/me")).status_code == 200, "cross_user_logout")
                with db.transaction():
                    guard(db)
                    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_admin")
                    result = db.execute("UPDATE pj2.users SET enabled=false WHERE user_id=%s AND enabled",
                                        (owned[keys[1]][0],))
                    check(result.rowcount == 1, "disable_fixture")
                await denied(app, tokens[1])
                async with browser(app) as c:
                    res = await post(c, "/login", dict(username=keys[1], password=pw))
                    check(res.status_code == 401, "disabled_login")
                with inspect_rows(db):
                    check(not db.execute("""SELECT 1 FROM pj2.sessions
                        WHERE user_id=%s AND revoked_at IS NULL""", (owned[keys[1]][0],)).fetchone(),
                        "disable_not_revoked")
                log("PASS expired=denied other_account_unaffected=true disabled=401 sessions_revoked=true")
        finally:
            cleanup(db, owned)
            log(f"PASS targeted_cleanup accounts={len(owned)} residual_accounts=0 residual_sessions=0")
    log("PJ2_S4_OK")
