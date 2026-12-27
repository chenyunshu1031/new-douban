"""S6 fast form, SQL binding, authorization and rendering tests. No local credentials."""
from datetime import datetime, timezone
from decimal import Decimal
import re
from unittest.mock import MagicMock

import httpx
import psycopg
from psycopg.pq import TransactionStatus
import pytest
from starlette.datastructures import QueryParams

from app import activity
from app.accounts import Accounts, InvalidSession
from app.catalog import Filters
from app.main import ORIGIN, create_app, templates
from app.security import SESSION, new_token, session_digest


def browser(store, token=None):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url=ORIGIN,
                             headers={"Origin": ORIGIN}, cookies={SESSION: token} if token else {})


def proof(text):
    return re.search(r'name="csrf" value="([a-f0-9]{64})"', text)[1]


def detail(key=17, name="测试者", body=None, votes=(0, 0, 0, 0, 0)):
    n = sum(votes)
    score = Decimal(sum(s * count for s, count in enumerate(votes, 1))) / n if n else None
    film = dict(work_id=key, title="测试片名", release_value="2000", credits=[], tags=["剧情"], score=9,
                scale_max=10, voter_count=123456, votes=n, mean_score=score, review_count=int(bool(body)),
                **{f"s{i}": count for i, count in enumerate(votes, 1)})
    data = dict(film=film, local_reviews=[], external_reviews=[], review_page=1, review_pages=1)
    if name:
        data["person"] = dict(nickname=name, body=body, stars=None, status=None, review_id=7 if body else None)
    if body:
        now = datetime.now(timezone.utc)
        data["local_reviews"] = [dict(author=name, body=body, review_id=7, created_at=now, updated_at=now)]
    return data


@pytest.mark.parametrize("value", ["0", "6", "-1", "2.5", "5.0", "２", " 4", "1 ", "01", "4\n", "", "NaN"])
@pytest.mark.parametrize("action", ["rate", "rerate"])
def test_stars_exact_ascii_range(action, value):
    with pytest.raises(ValueError):
        activity.validate(action, value)


@pytest.mark.parametrize("action,value", [
    ("status", "watched"), ("status", ""), ("like", "1"), ("unlike", ""), ("erase", "1"),
    ("review", " " * 54), ("edit", "\u200b"), ("review", "\x00文"), ("review", "字"*4001),
    ("edit", "文\x08本"), ("unrate", "4"), ("clear", "want"), ("unfollow", "1"),
])
def test_bad_operations_are_not_sent_to_sql(action, value):
    conn = MagicMock()
    with pytest.raises(ValueError):
        activity.apply(conn, b"test", 17, action, value)
    conn.execute.assert_not_called()


@pytest.mark.parametrize("op,value", [
    ("status", "want"), ("status", "doing"), ("status", "done"), ("clear", ""),
    ("rate", "1"), ("rerate", "5"), ("unrate", ""), ("erase", ""),
    ("review", "四千字"), ("edit", "  含单引号'和换行\r\n第二段  "),
])
def test_only_parameterized_session_scoped_functions(op, value):
    conn = MagicMock()
    digest = b"temporary"
    activity.apply(conn, digest, 27, op, value)
    first, last = [c.args for c in conn.execute.call_args_list]
    assert first[1] == (27,) and "work_type='movie'" in first[0]
    if op in {"status", "clear"}:
        assert "pj2.set_status" in last[0] and last[1] == (digest, 27, value or None)
    else:
        assert "pj2.interact" in last[0]
        assert last[1] == (digest, op, 27, value.strip().replace("\r\n", "\n") or None)
    assert "temporary" not in last[0] and "四千字" not in last[0]


def test_signed_snapshot_and_site_only_unrounded_order():
    db = MagicMock()
    db.info.transaction_status = TransactionStatus.IDLE
    identity = dict(actor="pj2_app", login="pj2_app", db="new_douban_test")
    db.execute.return_value.fetchone.side_effect = [identity, {"review_count": 0}, {"nickname": "测试者","user_id":1}]
    store = Accounts(None, db, 99)
    assert store.movie(17, 1, b"temporary")["person"]["nickname"] == "测试者"
    calls = [c.args for c in db.execute.call_args_list]
    assert "REPEATABLE READ" in calls[0][0] and "READ ONLY" not in calls[0][0]
    assert any("my_records" in c[0] and c[1] == (b"temporary", b"temporary", 17) for c in calls)
    assert "v_collections" in calls[-1][0] and calls[-1][1] == (17, 1)
    db.execute.return_value.fetchone.side_effect = [identity]
    store.ranking()
    sql = db.execute.call_args.args[0]
    assert "work_type='movie'" in sql and "votes > 0" in sql
    assert "mean_score DESC, votes DESC, work_id ASC" in sql
    assert "reference" not in sql and "round(" not in sql
    assert templates.env.filters["score"](Decimal("4.25")) == "4.3"


@pytest.mark.anyio
async def test_guest_and_stale_session():
    store = MagicMock()
    store.movie.return_value = detail(name=None)
    async with browser(store) as web:
        page = await web.get("/movies/17")
        assert "/login?movie=17" in page.text and "editor-form" not in page.text
        assert page.text.count("<progress ") == 5 and "暂无评分" in page.text
        assert "0 人评分" in page.text and "123,456 人评分" in page.text
        assert (await web.post("/movies/17/activity", data={"op":"clear"})).status_code == 401
        assert (await web.get("/movies/17/activity")).status_code == 405
        store.change.assert_not_called()
        web.cookies.set(SESSION, new_token(), domain="127.0.0.1", path="/")
        store.movie.side_effect = [InvalidSession, detail(name=None)]
        result = await web.get("/movies/17")
        assert SESSION not in web.cookies and "editor-form" not in result.text


@pytest.mark.anyio
async def test_detail_edit_forms_histogram_boundaries_and_actor():
    store = MagicMock()
    store.movie.return_value = detail(body="</textarea><script>x</script>", votes=(1, 0, 0, 1, 2))
    raw = new_token()
    async with browser(store, raw) as web:
        p = await web.get("/movies/17")
        assert raw not in p.text and "&lt;script&gt;" in p.text and "<script>x" not in p.text
        assert re.findall('<progress value="(\\d+)" max="4"', p.text) == ["2","1","0","0","1"]
        assert "3.8</strong>" in p.text and "4 人评分" in p.text and "9.0</strong>" in p.text
        base = "/movies/17/activity"
        fields = dict(csrf=proof(p.text), op="edit", value="字"*4000)
        for extra in ("review_id", "user_id", "work_id", "owner_id", "rating_id"):
            assert (await web.post(base, data=fields|{extra: "1"})).status_code == 400
            assert (await web.post(base+"?"+extra+"=1", data=fields)).status_code == 400
        assert (await web.post(base, data=fields|{"value":["1","2"]})).status_code == 400
        assert (await web.post(base, data=fields|{"csrf":"wrong"})).status_code == 403
        assert (await web.post("/movies/18/activity", data=fields)).status_code == 403
        assert (await web.post(base, headers={"Origin":"https://example.invalid"}, data=fields)).status_code == 403
        assert (await web.post(base+"?tab=lists", data=fields)).status_code == 400
        assert (await web.post(base, data=fields|{"value":"a"*66000})).status_code == 413
        store.change.assert_not_called()
        saved = await web.post(base+"?from=ranking", data=fields)
        assert saved.status_code == 303 and saved.headers["location"] == "/movies/17?from=ranking&saved=edit"
        store.change.assert_called_once_with(session_digest(raw), 17, "edit", "字"*4000)
        saved = await web.post(base+"?tag=one&tag=two&page=2&view=list&reviews=3", data=fields)
        assert saved.headers["location"] == "/movies/17?tag=one&tag=two&page=2&view=list&reviews=3&saved=edit"
        web.cookies.clear()
        web.cookies.set(SESSION, new_token())
        assert (await web.post(base, data=fields)).status_code == 403


@pytest.mark.anyio
@pytest.mark.parametrize("error,code", [
    (activity.NoOwnRecord,403), (activity.DuplicateRecord,409), (activity.UnavailableMovie,404),
    (InvalidSession,303), (psycopg.OperationalError,503),
])
async def test_controlled_changes_no_database_details(error, code):
    store = MagicMock()
    store.movie.return_value = detail()
    store.change.side_effect = error("do_not_print")
    async with browser(store, new_token()) as web:
        form = dict(csrf=proof((await web.get("/movies/17")).text), op="rate", value="3")
        r = await web.post("/movies/17/activity", data=form)
        assert r.status_code == code and "do_not_print" not in r.text
        if code == 303:
            assert r.headers["location"] == "/login?notice=expired"


@pytest.mark.anyio
async def test_profile_filters_proof_and_own_return():
    store = MagicMock()
    entries = [dict(work_id=i,title="影片"+str(i),release_value="2020",status=status,stars=None,body=None)
               for i, status in enumerate(activity.STATUS, 1)]
    store.profile.return_value = (dict(nickname="本人",registered_at=datetime.now(timezone.utc)), entries, [])
    async with browser(store, new_token()) as web:
        r = await web.get("/me?tab=status&state=doing")
        assert r.status_code == 200 and "影片2" in r.text and "影片1" not in r.text
        assert (await web.get("/me?tab=status&state=other")).status_code == 400
        fields = dict(csrf=proof(r.text.split('class="activity"')[1]), op="clear", value="")
        res = await web.post("/movies/2/activity?tab=status&state=doing", data=fields)
        assert res.headers["location"] == "/me?tab=status&state=doing&saved=clear"
        assert (await web.post("/movies/1/activity", data=fields)).status_code == 403


@pytest.mark.anyio
async def test_ranked_and_login_destination_cannot_redirect_outside():
    store = MagicMock()
    store.login.return_value = new_token()
    store.ranking.return_value = []
    async with browser(store) as web:
        assert "还没有电影上榜" in (await web.get("/ranking")).text
        store.ranking.return_value = [detail(votes=(0, 0, 0, 0, 2))["film"]]
        text = (await web.get("/ranking")).text
        assert "/movies/17?from=ranking" in text and "5.0</strong>" in text and "9.0</strong>" not in text
        assert Filters(ranked=True).link() == "/ranking"
        assert (await web.get("/login?movie=//example.invalid")).status_code == 400
        login = await web.get("/login?movie=17")
        assert "/register?movie=17" in login.text
        r = await web.post("/login?movie=17", data=dict(username="test", password=new_token(), csrf=proof(login.text)))
        assert r.status_code == 303 and r.headers["location"] == "/movies/17"

@pytest.mark.parametrize("origin,destination", [
    ("home", "/"), ("ranking", "/ranking"), ("feed", "/feed"),
    ("collections-45", "/collections/45"), ("people-6", "/people/6"),
    ("me-status-doing", "/me?tab=status&state=doing"), ("me-body", "/me?tab=body"),
])
def test_detail_back_link_keeps_origin_through_writes(origin, destination):
    filters = Filters.parse(QueryParams({"from": origin}))
    assert filters.back()[0] == destination
    assert filters.link(9, activity=True) == "/movies/9/activity?from=" + origin
    assert filters.auth_suffix(9) == "?movie=9&from=" + origin
    assert filters.link(9, reviews=2) == "/movies/9?reviews=2&from=" + origin


@pytest.mark.anyio
@pytest.mark.parametrize("query", [
    "movie=11&from=//example.invalid", "movie=2&from=people-0", "movie=2&from=collections-12/other",
    "movie=2&from=me-status-x", "movie=2&movie=3", "next=/movies&movie=3",
    "next=/movies&next=/ranking", "next=/movies&page=0", "movie=5&reviews=0",
])
async def test_return_links_reject_unknown_or_ambiguous_targets(query):
    async with browser(MagicMock()) as web:
        assert (await web.get("/login?" + query)).status_code == 400


@pytest.mark.anyio
@pytest.mark.parametrize("key", [None,17])
async def test_login_registration_switch_keeps_search(key):
    store = MagicMock()
    store.login.return_value = new_token()
    filters = Filters("星 & 空", ("科幻","冒险"), 2, "list")
    suffix = filters.auth_suffix(key)
    async with browser(store) as web:
        login = await web.get("/login" + suffix)
        assert "/register" + suffix.replace("&", "&amp;") in login.text
        response = await web.post("/login" + suffix, data=dict(
            username="test", password="test", csrf=proof(login.text)))
        assert response.headers["location"] == filters.link(key)
