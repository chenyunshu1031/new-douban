"""Fast checks of binding, URL handling, catalog privacy and empty states. No live DB here."""
from decimal import Decimal
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import httpx
import pytest
from psycopg.pq import TransactionStatus
from starlette.datastructures import QueryParams

from app.accounts import Accounts, InvalidSession
from app.catalog import Filters, MAX_ID, detail, matching_works, pages, positive
from app.main import ORIGIN, create_app, templates
from app.security import SESSION, new_token, session_digest


def client(store):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url=ORIGIN)


def empty(**values):
    return dict(films=[], options=[], total=0, pages=1, page=1, featured=None) | values


def test_filter_roundtrip_and_literal_wildcards():
    term = " 星!%_ +&? "
    f = Filters.parse(QueryParams([("q", term), ("tag", "科幻"), ("tag", "剧情"),
                                   ("tag", "科幻"), ("page", "2"), ("view", "list")]))
    assert f.pattern() == "%星!!!%!_ +&?%"
    assert f.tags == ("科幻", "剧情")
    for url in (f.link(), f.link(42), f.link(42, reviews=3)):
        assert not urlsplit(url).netloc
        assert Filters.parse(QueryParams(urlsplit(url).query)) == f
    assert Filters.parse(QueryParams(urlsplit(f.toggle("科幻")).query)) == Filters(f.q, ("剧情",), 1, "list")
    assert Filters.parse(QueryParams(urlsplit(f.toggle("冒险")).query)).tags == ("科幻", "剧情", "冒险")
    assert Filters.parse(QueryParams("q=+++&tag=+++")) == Filters()


@pytest.mark.parametrize("value", ["-1", "+1", "0", "2e0", "1.0", "", "２", "9"*100, str(MAX_ID+1)])
def test_only_bounded_ascii_integers(value):
    with pytest.raises(ValueError):
        positive(value, MAX_ID)


def test_single_snapshot_bound_search_order_and_detail():
    cn = MagicMock()
    cn.info.transaction_status = TransactionStatus.IDLE
    identity = dict(actor="pj2_app", login="pj2_app", db="new_douban_test")
    cn.execute.return_value.fetchone.side_effect = [identity, {"n": 7}]
    cn.execute.return_value.fetchall.side_effect = [[], []]
    store = Accounts(None, cn, 123)
    needle = "不是SQL' OR 1=1 --"
    f = Filters(needle, ("科幻", "冒险"), 9)
    results = store.browse(f)
    assert results["page"] == 2 and results["pages"] == 2
    calls = [c.args for c in cn.execute.call_args_list]
    assert "REPEATABLE READ, READ ONLY" in calls[0][0]
    bound = [a for a in calls if len(a)>1]
    assert len(bound) == 2
    match, _ = matching_works(f)
    assert all(needle not in stmt and "科幻" not in stmt and match in stmt
               and params["pattern"] == f.pattern() and params["tags"] == list(f.tags)
               for stmt, params in bound)
    assert "v_catalog" not in bound[0][0]
    assert "ORDER BY s.work_id LIMIT" in bound[1][0] and bound[1][0].endswith("ORDER BY film.work_id")
    assert bound[1][1]["source"] == 123 and bound[1][1]["offset"] == 5
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = dict(review_count=6)
    result = detail(conn, 123, 55, 3)
    assert result["review_page"] == result["review_pages"] == 2
    actual = [c.args for c in conn.execute.call_args_list]
    assert actual[0][1] == {"work":55, "source":123}
    assert "created_at DESC, review_id DESC" in actual[1][0] and actual[1][1] == (55,5,5)
    assert actual[2][1] == (55,123)
    assert [pages(n,5) for n in (0,1,5,6,10,11)] == [1,1,1,2,2,3]


def test_tag_intersection_uses_public_rows_and_bound_distinct_names():
    other = "x') OR true --"
    sql, bound = matching_works(Filters(tags=("科幻", other, "科幻")))
    assert bound == {"tags": ["科幻", other]}
    assert "科幻" not in sql and other not in sql
    assert "pj2.v_work_tags" in sql and "pj2.work_tags" not in sql and "@>" not in sql
    assert "GROUP BY wt.work_id" in sql and "HAVING count(*) = cardinality(" in sql
    assert "ILIKE" not in sql


def test_unfiltered_ids_skip_tag_lookup_and_keyword_is_literal():
    sql, bound = matching_works(Filters())
    assert "v_work_tags" not in sql and "ILIKE" not in sql and bound == {}
    sql, bound = matching_works(Filters("星!%_"))
    assert bound == {"pattern": "%星!!!%!_%"}
    assert "v_work_tags" not in sql and "ILIKE" in sql and "ESCAPE '!'" in sql


@pytest.mark.anyio
@pytest.mark.parametrize("path,code", [
    ("/movies?page=0", 400), ("/movies?q=1&q=2",400), ("/movies?page=1&page=2",400),
    ("/movies?view=unknown",400), ("/movies?q=%00",400), ("/movies?q="+"a"*101,400),
    ("/movies?tag="+"a"*81,400), ("/movies?"+"tag=a&"*33,400),
    ("/movies/1?reviews=-2",400), ("/movies/abc",404), ("/movies/0",404),
    ("/movies/"+str(MAX_ID+1),404), ("/movies/12?reviews=1&reviews=5",400),
])
async def test_bad_input_never_reaches_postgres(path,code):
    store = MagicMock()
    async with client(store) as web:
        response = await web.get(path)
        assert response.status_code == code
        assert 'application/json' not in response.headers["content-type"]
        assert not store.mock_calls


@pytest.mark.anyio
async def test_guest_empty_and_expired_sessions():
    store = MagicMock()
    store.browse.return_value = empty()
    store.movie.return_value = None
    async with client(store) as web:
        res = await web.get("/")
        assert res.status_code == 200 and "没有找到符合条件的电影" in res.text
        store.viewer.assert_not_called()
        token = new_token()
        web.cookies.set(SESSION, token, domain="127.0.0.1", path="/")
        store.viewer.side_effect = InvalidSession
        res = await web.get("/movies", params={"q": "<script>bad</script>", "tag":"<标签>"})
        assert res.status_code == 200 and token not in res.text and SESSION not in web.cookies
        assert "&lt;script&gt;" in res.text and "&lt;标签&gt;" in res.text and "<script>bad" not in res.text
        store.viewer.assert_called_once_with(session_digest(token))
        assert (await web.get("/movies/888")).status_code == 404
        assert (await web.post("/movies/888", headers={"Origin":ORIGIN})).status_code == 405
        response = await web.get("/movies?page=99&tag=one&view=list")
        assert response.status_code == 303 and response.headers["location"] == "/movies?tag=one&view=list"
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_logged_in_catalog_never_uses_private_profile():
    store = MagicMock()
    store.viewer.return_value = {"nickname":"<影迷>"}
    store.browse.return_value = empty()
    async with client(store) as web:
        raw = new_token()
        web.cookies.set(SESSION, raw, domain="127.0.0.1", path="/")
        response = await web.get("/movies?tag=a&tag=b&q=moon")
        assert response.status_code == 200 and "&lt;影迷&gt;" in response.text and raw not in response.text
        store.profile.assert_not_called()
        store.browse.assert_called_once_with(Filters("moon", ("a", "b")), home=False)
        assert response.text.count('name="tag"') == 2


@pytest.mark.parametrize("value,limit", [(9,10), (Decimal("9.6"),10), (Decimal("3.5"),5)])
def test_five_star_icons_use_each_source_scale(value,limit):
    macro = templates.env.get_template("_film.html").module.starbar
    html = str(macro(value, limit))
    assert html.count("<svg") == 5
    assert html.count('class="filled"')*2 + html.count('class="half"') == round(value*10/limit)
