"""S7 fast tests use test doubles. PostgreSQL and Edge are exercised by scripts.verify_s7."""
from datetime import datetime, timezone
from pathlib import Path
import re
from unittest.mock import MagicMock

import httpx
import pytest

from app import community
from app.main import ORIGIN, create_app
from app.security import SESSION, new_token, session_digest

NOW = datetime.now(timezone.utc)
MEMBER = {"user_id": 2, "nickname": "影友乙"}
VIEWER = {"user_id": 1, "nickname": "测试甲"}
FILM = dict(work_id=3, title="测试片名", release_value="2001", credits=[], tags=[], added_at=NOW)
COLLECTION = dict(collection_id=6, owner_id=1, nickname="测试甲", name="喜欢的作品", description="说明",
                  created_at=NOW, size=1, covers=[FILM])
REVIEW = dict(FILM, review_id=11, body="<script>电影</script>", likes=4, author_id=2, author="影友乙",
              created_at=NOW, updated_at=NOW)


def context(digest, section, target=None):
    person = VIEWER if digest else None
    return dict(section=section, person=person, following={2}, followers={2}, member=MEMBER, people=[MEMBER],
                lists=[COLLECTION], reviews=[REVIEW], collection=COLLECTION, owner=bool(digest),
                entries=[dict(FILM, reason="推荐理由")], options=[FILM],
                events=[dict(REVIEW, **MEMBER, kind="review", event_id=11),
                        dict(FILM, **MEMBER, kind="rating", event_id=9, created_at=NOW, stars=5)])


def client(store, raw=None):
    store.social.side_effect = context
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)),base_url=ORIGIN,
                             headers={"Origin": ORIGIN}, cookies={SESSION: raw} if raw else {})


def token(html, path):
    form = re.search(r'<form [^>]*action="' + re.escape(path) + r'"[^>]*>(.*?)</form>', html, re.S)
    assert form, path
    return re.search(r'name="csrf" value="([a-f0-9]{64})"', form[1])[1]


@pytest.mark.parametrize("s", ["", "0", "-1", "000", "２", "1 OR 1=1", str(2**63), "1\n", "1.0"])
def test_only_positive_owned_targets(s):
    with pytest.raises(community.Problem):
        community.key(s)


@pytest.mark.parametrize("text,limit", [("   ",160), ("\u200b",160), ("字"*161,160), ("字"*2001,2000),
                                         ("词"*1001,1000), ("1\x00",2000), ("换\n行",160)])
def test_limits(text, limit):
    with pytest.raises(community.Problem):
        community.clean(text, "文本", limit, single_line=limit == 160)


def test_reason_optional_and_limits_match_postgres():
    assert community.clean("   ", "推荐语", 1000, optional=True) is None
    for n in (160, 1000, 2000):
        assert community.clean("字"*n, "文本", n) == "字"*n
    assert community.clean(" 前\r\n后 ", "文本", 2000) == "前\n后"


@pytest.mark.parametrize("via", ["//bad.example", "https://bad.example", "/people/1/test", "/people/0",
                                  "/people/1?x=2", "/people/1\\example", "/logout", "/feed#section"])
def test_login_whitelist(via):
    assert not community.destination(via)


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/collections","/collections/6","/people","/people/2"])
async def test_public_without_private_controls(path):
    store = MagicMock()
    async with client(store) as c:
        page = await c.get(path)
        assert page.status_code == 200 and 'method="post"' not in page.text
        assert 'name="csrf"' not in page.text
        assert "<script>电影" not in page.text
        if path == "/people/2":
            assert "&lt;script&gt;电影&lt;/script&gt;" in page.text
            assert re.search(r'<span class="like-count"[^>]*>4</span>', page.text)


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/feed","/following","/followers"])
async def test_private_pages_require_login(path):
    store = MagicMock()
    async with client(store) as c:
        r = await c.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login?next="+path
        login = await c.get(r.headers["location"])
        assert "/register?next="+path in login.text
        assert (await c.get("/login?next=//example.invalid")).status_code == 400
        store.social.assert_not_called()


@pytest.mark.anyio
async def test_scope_actor_and_route_bound_proof():
    raw = new_token()
    store = MagicMock()
    store.social_change.return_value = "/collections/6"
    async with client(store, raw) as c:
        for path in ("/collections","/collections/6","/people","/people/2","/feed","/following","/followers"):
            response = await c.get(path)
            assert response.status_code == 200 and raw not in response.text
        page = await c.get("/collections/6")
        path = "/collections/6/edit"
        form = dict(csrf=token(page.text, path), name="保留编号", description="新简介")
        for extra in ("owner_id","user_id","collection_id","review_id","op"):
            assert (await c.post(path,data=form | {extra:"1"})).status_code == 400
        assert (await c.post(path+"?user_id=1",data=form)).status_code == 400
        assert (await c.post(path, data=form|{"name":["a","b"]})).status_code == 400
        assert (await c.post(path,data=form,headers={"Origin":"https://other.invalid"})).status_code == 403
        assert (await c.post("/collections/7/edit",data=form)).status_code == 403
        assert (await c.post("/collections/6/delete",data=form)).status_code == 403
        store.social_change.assert_not_called()
        assert (await c.post(path,data=form)).status_code == 303
        digest,kind,ids,_ = store.social_change.call_args.args
        assert digest == session_digest(raw) and kind=="edit" and ids=={"cid":6}
        c.cookies.clear()
        c.cookies.set(SESSION,new_token())
        assert (await c.post(path,data=form)).status_code == 403


@pytest.mark.anyio
async def test_every_write_rejects_guest():
    store = MagicMock()
    async with client(store) as c:
        for path in community.FORMS:
            url = path.format(cid=6, review=11, movie=3, member=2)
            assert (await c.post(url,data={"op":"like"})).status_code == 401
        store.social_change.assert_not_called()


@pytest.mark.anyio
async def test_like_routes_and_json_boundaries():
    store = MagicMock()
    store.reactions.return_value = {"11": {"total":5,"liked":True}}
    store.social_change.return_value = "/feed"
    async with client(store,new_token()) as c:
        html = (await c.get("/feed")).text
        assert html.count('class="like-form"') == 1
        path = "/movies/3/reviews/11/like"
        data = dict(csrf=token(html,path),op="like",via="feed")
        assert (await c.post(path,data=data|{"external_id":"9"})).status_code == 400
        assert (await c.post("/movies/4/reviews/11/like",data=data)).status_code == 403
        r = await c.post(path,data=data,headers={"Accept":"application/json"})
        assert r.json() == store.reactions.return_value
        assert (await c.get("/reviews/likes?id=11&id=11")).json() == r.json()
        assert store.reactions.call_args.args[1] == [11]
        for query in ("", "id=0", "user_id=4", "id=invalid", "id=1&"*51):
            assert (await c.get("/reviews/likes?"+query)).status_code == 400


@pytest.mark.parametrize("op,via", [("like","//bad"),("erase","user"),("unlike","people")])
def test_react_only_uses_local_operation(op,via):
    conn = MagicMock()
    with pytest.raises(community.Problem):
        community.react(conn,b"session",{"movie":3,"review":11},{"op":op,"via":via})
    conn.execute.assert_not_called()


def test_no_external_reviews_reach_function():
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    with pytest.raises(community.Problem) as caught:
        community.react(conn,b"session",{"movie":3,"review":11},{"op":"like","via":"movie"})
    assert caught.value.code == 404 and conn.execute.call_count == 1
    sql,params = conn.execute.call_args.args
    assert params==(11,3) and "pj2.v_reviews" in sql and "external" not in sql


def test_bound_parameters_and_stable_sort():
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = VIEWER
    conn.execute.return_value.fetchall.return_value = []
    text = "那天的电影 ' OR 1=1 --"
    community.write(conn,b"hash","edit",{"cid":17},dict(name=text,description="介绍"))
    sql, params = conn.execute.call_args.args
    assert text not in sql and "pj2.edit_collection" in sql and params==(b"hash",17,text,"介绍")
    community.read(conn,b"hash","feed")
    sql, params=conn.execute.call_args.args
    assert "pj2.my_feed" in sql and "f.created_at DESC, f.kind DESC, f.event_id DESC" in sql
    assert "updated_at" not in sql and params == (b"hash",)


def test_incremental_sql_keeps_the_24_tables_and_limits_grants():
    init=Path(__file__).resolve().parents[1]/"database"/"init"
    text=(init/"07b_social.sql").read_text(encoding="utf8")
    assert text.count("CREATE FUNCTION pj2.") == 2
    assert text.count("SECURITY DEFINER SET search_path=pg_catalog,pg_temp")==2
    assert "UPDATE(description) ON pj2.collections TO pj2_guard" in text
    assert "WHERE collection_id=p_list AND owner_id=who" in text
    assert "l.user_id=who AND l.review_id=ANY(p_reviews)" in text
    assert not re.search(r"(?i)\b(DROP|CREATE TABLE|TRUNCATE|ALTER ROLE|DELETE FROM)\b",text)
    assert not re.search(r"(?is)GRANT\s+(?:SELECT|INSERT|DELETE|UPDATE)[^;]+TO pj2_app",text)


@pytest.mark.anyio
async def test_forged_follower_or_review_author_never_reaches_writer():
    store = MagicMock()
    async with client(store, new_token()) as c:
        for url, path, fields in [
            ("/people", "/people/2/follow", dict(op="unfollow", via="people", follower_id="2")),
            ("/feed", "/movies/3/reviews/11/like", dict(op="like", via="feed", author_id="1")),
            ("/collections/6", "/collections/6/items/3/remove", dict(owner_id="2")),
        ]:
            fields["csrf"] = token((await c.get(url)).text, path)
            assert (await c.post(path, data=fields)).status_code == 400
        store.social_change.assert_not_called()


@pytest.mark.anyio
async def test_expired_session_loses_write_controls_and_private_navigation():
    from app.accounts import InvalidSession

    def expired(digest, section, target=None):
        if digest:
            raise InvalidSession
        return context(None, section, target)

    store = MagicMock()
    async with client(store, new_token()) as c:
        store.social.side_effect = expired
        res = await c.get("/people/2")
        assert res.status_code == 200 and "登录关注" in res.text
        assert "like-form" not in res.text and 'action="/people/2/follow"' not in res.text
        res = await c.get("/feed", headers={"Cookie": SESSION + "=" + new_token()})
        assert res.status_code == 303 and res.headers["location"] == "/login?notice=expired&next=/feed"


def test_s7_legacy_database_requires_explicit_install(monkeypatch):
    from scripts import s7_db

    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    monkeypatch.setattr(s7_db, "local_connection", factory)
    monkeypatch.setattr(s7_db, "guard", MagicMock())
    monkeypatch.setattr(s7_db, "guard_owner", MagicMock())
    monkeypatch.setattr(s7_db, "check_release", lambda db: False)
    with pytest.raises(RuntimeError, match="s7_setup_required"):
        s7_db.prepare(None, lambda _: None)
    db.execute.assert_not_called()


@pytest.mark.parametrize("n", [0, 1, 2])
def test_s7_ownership_and_definition_mismatches_fail_before_install(n):
    from scripts import s7_db

    db = MagicMock()
    db.execute.return_value.fetchone.return_value = {"n": n}
    db.execute.return_value.fetchall.return_value = [{"prosrc": "unrecognized"}]
    with pytest.raises(RuntimeError, match="unexpected_s7_" + ("owners" if n < 2 else "definitions")):
        s7_db.check_release(db)
    assert not any("CREATE FUNCTION" in call.args[0] for call in db.execute.call_args_list)


def test_writers_cleanup_refuses_another_session(monkeypatch):
    from scripts import s7_concurrency as writers

    db = MagicMock()
    monkeypatch.setattr(writers, "guard", MagicMock())
    monkeypatch.setattr(writers, "guard_owner", MagicMock())
    db.execute.return_value.fetchone.return_value = {"verified": True}
    db.execute.return_value.fetchall.return_value = [{"ok": True}, {"ok": False}]
    fixture = writers.Pair("test", 1, 2, b"a", b"b", 3, 4, 5)
    with pytest.raises(RuntimeError, match="unexpected_session"):
        writers.cleanup(db, fixture)
    assert not any("DELETE FROM" in call.args[0] for call in db.execute.call_args_list)


def test_writer_exception_still_closes_fixture(monkeypatch):
    from scripts import s7_concurrency as writers

    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    fixture = writers.Pair("test", 1, 2, b"a", b"b", 3, 4, 5)
    clean = MagicMock()
    monkeypatch.setattr(writers, "local_connection", factory)
    monkeypatch.setattr(writers, "setup", lambda db, movie: fixture)
    monkeypatch.setattr(writers, "contend", MagicMock(side_effect=RuntimeError("writer_failed")))
    monkeypatch.setattr(writers, "cleanup", clean)
    with pytest.raises(RuntimeError, match="writer_failed"):
        writers.verify_writers(None, 5, lambda _: None)
    clean.assert_called_once_with(db, fixture)
