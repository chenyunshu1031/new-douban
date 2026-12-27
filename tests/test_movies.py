"""Offline S3 tests. No PostgreSQL authentication and no internet requests."""
from copy import deepcopy
import json
from unittest.mock import MagicMock

import httpx
import pytest

from scripts import collect_movies as collect
from scripts import import_movies as importer
from scripts import movie_db as db
from scripts import movie_io
from scripts.clean_movies import clean
from scripts.movie_io import (BASE, MARK, REAL, SAMPLE, SYNTHETIC, digest,
                              parse_json, read, write_new)


@pytest.fixture
def batch():
    return collect.synthetic_batch()


def test_balanced_reproducible_sample(batch):
    result = clean(batch)
    assert result == read(SAMPLE)
    assert result["source"] == SYNTHETIC and result["synthetic"] is True
    assert result["counts"] == {"input": 12, "valid": 5, "duplicates": 1, "rejected": 6}
    assert [i["code"] for i in result["issues"]] == [
        "directors", "rating_bounds", "release", "reviews", "conflicting_id", "conflicting_id"]
    rows = [r["item"] for r in result["records"]]
    assert rows[0]["tags"] == ["科幻", "剧情"]
    assert len(rows[0]["creators"]) == 2
    assert rows[1]["title"] == rows[2]["title"] and rows[1]["external_id"] != rows[2]["external_id"]
    assert rows[2]["rating"]["voter_count"] is None
    assert all(r["title"].startswith(MARK) and r["locator"].startswith("synthetic://")
               and all(v["body"].startswith(MARK) for v in r["reviews"]) for r in rows)


@pytest.mark.parametrize("field,bad", [
    ("title", " "), ("title", "没有合成标记"), ("release", "2024-13"), ("tags", []),
    ("directors", [" "]), ("synopsis", "\x00"), ("voters", -1), ("voters", True),
    ("score", "NaN"), ("score", "Infinity"), ("minimum", "10"), ("duration", "PT0M"),
    ("observed_at", "2026-12-26"), ("locator", "https://example.invalid"),
    ("reviews", [{"comment_key": "12", "body": None}]),
])
def test_bad_record_isolated(field, bad, batch):
    batch["records"] = batch["records"][:2]
    batch["records"][0][field] = bad
    result = clean(batch)
    assert result["counts"]["rejected"] == 1
    assert [r["item"]["external_id"] for r in result["records"]] == ["102"]


def test_bad_json_and_untrusted_envelope(batch):
    for data in ('{"id":1,"id":2}', '{"score":NaN}'):
        with pytest.raises(ValueError):
            parse_json(data)
    batch["synthetic"] = False
    with pytest.raises(ValueError):
        clean(batch)


def test_offline_parser_keeps_review_key_and_omits_user_fields():
    source = read(collect.REPO / "tests/fixtures/synthetic_movies.json")["movies"][0]
    page = collect.fixture_page(source).replace(
        b'<span class="short">', b'<a class="user">private-test-user</a><span class="short">')
    row = collect.extract(page, "101", "2026-12-26T00:00:00Z", True)
    assert row["reviews"][0]["comment_key"] == "1011"
    assert "private-test-user" not in json.dumps(row)
    with pytest.raises(ValueError, match="subject_mismatch"):
        collect.extract(page, "102", "2026-12-26T00:00:00Z", True)
    with pytest.raises(ValueError):
        collect.extract(b"<html>Please log in</html>", "101", "2026-12-26T00:00:00Z", True)


@pytest.mark.parametrize("ids", [None, [], ["../abc"], ["101", "101"], [1], ["0"],
                                 [str(i) for i in range(1, 12)]])
def test_invalid_subjects_never_start_network(ids, monkeypatch):
    client = MagicMock(side_effect=AssertionError("unexpected network"))
    monkeypatch.setattr(collect.httpx, "Client", client)
    with pytest.raises(ValueError, match="invalid_subjects"):
        collect.collect_public(ids)
    client.assert_not_called()


def test_offline_transport_parses_fixture_and_drops_cookies():
    source = read(collect.REPO / "tests/fixtures/synthetic_movies.json")["movies"][0]
    body = collect.fixture_page(source)
    def reply(request):
        assert "cookie" not in request.headers and "authorization" not in request.headers
        return httpx.Response(200, content=body, headers={"content-type": "text/html; charset=utf-8"})
    with httpx.Client(transport=httpx.MockTransport(reply), cookies={"mock": "do-not-send"}) as client:
        page = collect.fetch(client, "https://example.invalid/101", "text/html")
    row = collect.extract(page, "101", "2026-12-26T00:00:00Z", True)
    assert row["page_sha256"] == digest(body) and row["title"].startswith(MARK)


@pytest.mark.parametrize("rules", ["", "not a rule", "User-agent: *\n# interrupted"])
def test_incomplete_robots_fails_closed(rules, monkeypatch):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=rules)))
    monkeypatch.setattr(collect.httpx, "Client", lambda **kw: client)
    with pytest.raises(ValueError, match="unreadable_robots"):
        collect.collect_public(["101"])


def test_robots_denial_blocks_subjects(monkeypatch):
    calls = []
    def reply(request):
        calls.append(str(request.url))
        return httpx.Response(200, text="User-agent: *\nDisallow: /subject/\n")
    client = httpx.Client(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(collect.httpx, "Client", lambda **kw: client)
    with pytest.raises(ValueError, match="robots_disallow"):
        collect.collect_public(["101"])
    assert calls == [BASE + "/robots.txt"]


def test_mock_collection_respects_delay_and_rejects_disguised_fixture(monkeypatch):
    host = "https://fixture.invalid"
    monkeypatch.setattr(collect, "BASE", host)
    monkeypatch.setattr(movie_io, "BASE", host)
    calls, delays = [], []
    monkeypatch.setattr(collect.time, "sleep", delays.append)
    fake = read(collect.REPO / "tests/fixtures/synthetic_movies.json")["movies"][0]
    page = collect.fixture_page(fake).replace(b"synthetic://pj2/movie/101", b"/subject/101/")

    def reply(request):
        assert request.url.host == "fixture.invalid"
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /subject/\nCrawl-delay: 17\n")
        return httpx.Response(200, content=page, headers={"content-type": "text/html"})

    client = httpx.Client(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(collect.httpx, "Client", lambda **kw: client)
    result = clean(collect.collect_public(["101"]))
    assert calls == ["/robots.txt", "/subject/101/"] and delays == [17]
    assert result["records"] == [] and result["issues"] == [{"row": 1, "code": "synthetic_label"}]


@pytest.mark.parametrize("status", [302, 403, 429, 503])
def test_http_errors_are_not_retried_or_followed(status):
    calls = []
    def reply(request):
        calls.append(str(request.url))
        return httpx.Response(status, headers={"Location": BASE + "/next"})
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(ValueError):
            collect.fetch(client, BASE, "text/html")
    assert len(calls) == 1


def test_reject_modification_before_connection(tmp_path, batch):
    raw, sample = tmp_path / "raw.json", tmp_path / "clean.json"
    write_new(raw, batch)
    changed = deepcopy(clean(batch))
    changed["records"][0]["item"]["title"] = "篡改"
    write_new(sample, changed)
    with pytest.raises(ValueError, match="clean_file_mismatch"):
        importer.checked_batch(raw, sample)
    with pytest.raises(ValueError, match="cannot_commit_synthetic"):
        importer.checked_batch(raw, SAMPLE, commit=True)
    with pytest.raises(ValueError, match="output_exists"):
        write_new(raw, {})


def test_refuse_relabeling_or_incomplete_real_provenance(batch):
    with pytest.raises(ValueError, match="source_mismatch"):
        clean(batch | {"source": REAL})
    with pytest.raises(ValueError, match="unknown_input_method"):
        clean(batch | {"synthetic": False, "source": REAL, "policy_ref": movie_io.LOCAL_POLICY})
    with pytest.raises(ValueError, match="private_file_inside_repo"):
        collect.local_only(SAMPLE)


def test_receipt_reconciliation_rejects_partial_batch(batch):
    conn = MagicMock()
    def execute(query, params=None):
        cur = MagicMock()
        if isinstance(query, str) and "current_user AS actor" in query:
            cur.fetchone.return_value = {"actor": "pj2_ingest", "login": "pj2_ingest"}
        if isinstance(query, str) and "pj2.import_work" in query:
            cur.fetchone.return_value = {"work_id": 1, "payload_digest": b"mock"}
        cur.fetchall.return_value = []
        return cur
    conn.execute.side_effect = execute
    with pytest.raises(ValueError, match="receipt_difference"):
        db.import_batch(conn, clean(batch))
    assert conn.transaction.return_value.__exit__.call_args.args[0] is ValueError


def test_offline_and_forbidden_commit_never_authenticate(monkeypatch):
    auth = MagicMock(side_effect=AssertionError("must not prompt"))
    monkeypatch.setattr(importer, "authenticate", auth)
    monkeypatch.setattr(importer.sys, "argv", ["import_movies", "--offline"])
    assert importer.main() == 0
    monkeypatch.setattr(importer.sys, "argv", ["import_movies", "--commit"])
    with pytest.raises(SystemExit) as exc:
        importer.main()
    assert exc.value.code == 2
    auth.assert_not_called()


@pytest.mark.parametrize("field", ["db", "actor", "login", "address", "port", "instance", "marker",
                                    "release", "owner", "version", "replica", "roles"])
def test_unapproved_target_stops_before_lock_or_write(field):
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = db.EXPECTED | {field: "wrong"}
    with pytest.raises(ValueError, match="unexpected_database"):
        db.guard(conn)
    assert conn.execute.call_count == 1 and conn.execute.call_args.args[0].lstrip().startswith("SELECT")


def test_connect_has_single_pinned_target(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(db.psycopg, "connect", connect)
    db.connect("unit-test-only")
    options = connect.call_args.kwargs
    assert options["hostaddr"] == options["host"] == "127.0.0.1"
    assert options["dbname"] == "new_douban_test" and options["port"] == 5432
    assert "search_path=pg_catalog,pg_temp" in options["options"]


def mock_saved_html(tmp_path):
    """Fictional course data in a temporary file. Never passed to a real database."""
    movie = read(collect.REPO / "tests/fixtures/synthetic_movies.json")["movies"][0]
    page = collect.fixture_page(movie).decode().replace("synthetic://pj2/movie/101", "/subject/101/")
    page = page.replace(MARK, "测试样例").split('<div class="comment-item"')[0]
    page = ('<title>离线解析测试</title><link rel="canonical" href="' + BASE +
            '/subject/101/">' + page + '<div data-cid="11" class="comment-item">'
            '<a href="/people/unwanted/">unwanted</a><span class="short">联系我 @ignored</span></div>'
            '<div class="comment-item" id="comment-12"><span class="short">短评 &amp; 片名</span></div>'
            '<div class="comment-item" data-cid="13"><span class="short">' + "测试" * 65 +
            '</span></div><div class="comment-item" data-cid="14"><span class="short">多余</span></div>')
    path = tmp_path / "101.html"
    path.write_text(page, encoding="utf8")
    return path


def test_saved_html_private_fields_and_no_network(tmp_path, monkeypatch):
    client = MagicMock(side_effect=AssertionError("unexpected network"))
    monkeypatch.setattr(collect.httpx, "Client", client)
    path = mock_saved_html(tmp_path)
    raw = collect.saved_pages([path])
    assert raw["method"] == "saved_html" and raw["source"] == REAL
    assert raw == collect.saved_pages([path])
    assert not any(x in json.dumps(raw) for x in ["unwanted", "ignored", "sha256"])
    assert raw["records"][0]["reviews"][0] == {"comment_key": "12", "body": "短评 & 片名"}
    assert len(raw["records"][0]["reviews"]) == 2
    assert len(raw["records"][0]["reviews"][1]["body"]) == 60
    result = clean(raw)
    assert result["counts"] == {"input": 1, "valid": 1, "duplicates": 0, "rejected": 0}
    assert "sha256" not in json.dumps(result)
    for change in ["联系微信", "test@example.invalid", "https://example.invalid/", "123 4567 8901"]:
        modified = deepcopy(raw)
        modified["records"][0]["reviews"][0]["body"] = change
        assert clean(modified)["issues"][0]["code"] == "review_privacy"
    with pytest.raises(ValueError, match="invalid_subjects"):
        collect.saved_pages([path, path])
    with pytest.raises(ValueError, match="subject_mismatch"):
        collect.extract(path.read_bytes(), "102", "2026-12-26T00:00:00Z")
    client.assert_not_called()


def test_saved_html_import_one_command_offline(tmp_path, monkeypatch):
    path = mock_saved_html(tmp_path)
    monkeypatch.setattr(movie_io, "LOCAL", tmp_path / "private")
    monkeypatch.setattr(importer, "authenticate", MagicMock(side_effect=AssertionError("no PG")))
    monkeypatch.setattr(importer.sys, "argv", ["import_movies", "--html", str(path), "--offline"])
    assert importer.main() == 0 and importer.main() == 0
    raw_path = movie_io.LOCAL / "raw/101.json"
    clean_path = movie_io.LOCAL / "clean/101.json"
    assert read(clean_path) == importer.checked_batch(raw_path, clean_path, commit=True)
    assert read(clean_path)["records"][0]["item"]["locator"] == BASE + "/subject/101/"


@pytest.mark.parametrize("html", ["<title>安全验证</title>", "<title>登录豆瓣</title>", "<body>无条目</body>"])
def test_non_movie_never_authenticates(tmp_path, html, monkeypatch):
    path = tmp_path / "101.html"
    path.write_text(html, encoding="utf8")
    monkeypatch.setattr(importer, "authenticate", MagicMock(side_effect=AssertionError("no PG")))
    monkeypatch.setattr(importer.sys, "argv", ["import_movies", "--html", str(path), "--commit"])
    assert importer.main() == 1
    importer.authenticate.assert_not_called()


@pytest.mark.parametrize("location,code", [("https://sec.douban.com/x?key=private", "http_302_verification"),
                                            ("/login?private=1", "http_302_login"),
                                            ("/other", "http_302_redirect")])
def test_real_redirect_shape_stops_all_requests(monkeypatch, location, code):
    calls = []
    def reply(request):
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /search\n")
        return httpx.Response(302, headers={"Location": location})
    client = httpx.Client(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(collect.httpx, "Client", lambda **kw: client)
    monkeypatch.setattr(collect.time, "sleep", lambda delay: None)
    with pytest.raises(ValueError) as exc:
        collect.collect_public(["101", "102"])
    assert movie_io.error_code(exc.value) == code
    assert calls == ["/robots.txt", "/subject/101/"]


def test_bad_sample_does_not_reach_database(tmp_path, monkeypatch):
    raw = collect.saved_pages([mock_saved_html(tmp_path)])
    raw["records"][0]["reviews"] = []
    path = tmp_path / "bad.json"
    write_new(path, raw)
    monkeypatch.setattr(movie_io, "LOCAL", tmp_path / "private")
    monkeypatch.setattr(importer, "authenticate", MagicMock(side_effect=AssertionError("no PG")))
    monkeypatch.setattr(importer.sys, "argv", ["import_movies", "--raw", str(path), "--commit"])
    assert importer.main() == 1
    importer.authenticate.assert_not_called()


def test_first_movie_then_nine_and_same_batch_replay():
    def data(ids):
        return {"batch_key": "b", "records": [{"item": {"external_id": str(i)}} for i in ids]}
    first = dict(external_id="1", work_state="active", batch_state="accepted", batch_key="b")
    assert db.check_stage(data([1]), [])
    assert not db.check_stage(data([1]), [first])
    assert db.check_stage(data(range(2, 11)), [first])
    with pytest.raises(ValueError, match="verify_one_movie_first"):
        db.check_stage(data([1, 2]), [])
    with pytest.raises(ValueError, match="local_sample_limit"):
        db.check_stage(data(range(2, 12)), [first])
    with pytest.raises(ValueError, match="use_original_batch_for_replay"):
        db.check_stage(data([1, 2]), [first])
    with pytest.raises(ValueError, match="previous_batch_unavailable"):
        db.check_stage(data([2]), [first | {"work_state": "draft"}])


def test_incomplete_html_can_be_corrected_before_import(tmp_path, monkeypatch):
    monkeypatch.setattr(movie_io, "LOCAL", tmp_path / "private")
    path = mock_saved_html(tmp_path)
    page = path.read_text(encoding="utf-8")
    path.write_text(page.split('<div data-cid=')[0], encoding="utf-8")
    with pytest.raises(ValueError, match="invalid_row_1_reviews"):
        importer.checked_batch(None, html=[path])
    assert not movie_io.LOCAL.exists()
    path.write_text(page, encoding="utf-8")
    assert importer.checked_batch(None, html=[path])["counts"]["valid"] == 1


def test_previously_closed_source_stays_closed(monkeypatch):
    conn = MagicMock()
    monkeypatch.setattr(db, "role", MagicMock())
    conn.execute.return_value.fetchone.return_value = None
    with pytest.raises(ValueError, match="database_source_not_approved"):
        db.register_source(conn, {"source": REAL, "policy_ref": movie_io.LOCAL_POLICY})
    assert not any("UPDATE pj2.sources" in call.args[0] for call in conn.execute.call_args_list)


@pytest.mark.parametrize("commit", [False, True])
def test_commit_needs_separate_readback(tmp_path, monkeypatch, commit):
    # Only the real PostgreSQL test can establish persistence. Here check transaction routing.
    data = clean(collect.saved_pages([mock_saved_html(tmp_path)]))
    conn, log = MagicMock(), MagicMock()
    args = MagicMock(commit=commit)
    monkeypatch.setattr(importer, "guard", MagicMock())
    monkeypatch.setattr(importer, "stage_local", MagicMock(return_value=({"101": (3, 5)}, 1, 2, 0, True)))
    monkeypatch.setattr(importer, "match_views", MagicMock(return_value=(2, 0)))
    importer.run(conn, data, args, log)
    conn.transaction.assert_any_call(force_rollback=not commit)
    if commit:
        assert conn.transaction.call_count == 2 and importer.guard.call_count == 2
        conn.execute.assert_any_call("SET TRANSACTION READ ONLY")
        importer.match_views.assert_called_once_with(conn, data, {"101": (3, 5)}, 1, new=False)
    else:
        assert conn.transaction.call_count == 1
        importer.match_views.assert_not_called()
        assert all("COMMITTED" not in c.args[0] for c in log.call_args_list)


def test_verify_sql_separates_reference_scores():
    sql = (collect.REPO / "database/check_movies.sql").read_text(encoding="utf-8")
    assert sql.count(";") == 1 and "current_database() = 'new_douban_test'" in sql
    for key in ("src.source_code = 'douban_movie'", "ref.score", "w.votes", "w.mean_score",
                "pj2.v_external_reviews", "r.locator", "LEFT JOIN LATERAL"):
        assert key in sql
    assert not any(word in sql.upper().split() for word in ("DELETE", "UPDATE", "DROP", "INSERT", "ALTER"))
