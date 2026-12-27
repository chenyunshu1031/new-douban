"""S4 offline tests. HTTP doubles never replace the PostgreSQL integration run."""
from datetime import datetime, timezone
from hashlib import sha256
import re
from unittest.mock import MagicMock

from argon2 import extract_parameters, Type
import httpx
import psycopg
import pytest

from app.accounts import Accounts, DuplicateUser, InvalidLogin, InvalidSession
from app.main import create_app, ORIGIN
from app.security import (HASHER, LIFETIME, SESSION, FormLimit, check_password, display_name,
                          new_token, password_matches, session_digest, username_key)
from scripts import s4_db


def test_normalization_and_password_policy():
    assert username_key("  ＷaＴＣＨer ") == "watcher"
    assert username_key("Straße") == username_key("STRASSE")
    assert username_key("É") == username_key("e\u0301")
    assert display_name(" 同名 影迷  ") == "同名 影迷"
    value = "  " + new_token() + " "
    check_password(value, value)
    first, second = HASHER.hash(value), HASHER.hash(value)
    spec = extract_parameters(first)
    assert first != second and spec.type == Type.ID and spec.salt_len >= 16
    assert spec.memory_cost >= 19456 and spec.time_cost >= 2
    assert password_matches(first, value) and not password_matches(first, value.strip())
    assert not password_matches(None, value) and not password_matches("$argon2id$invalid", value)


@pytest.mark.parametrize("bad", ["", "   ", "内 部", "a\u200bb", "a\x00b", "x"*65, "ß"*33])
def test_reject_bad_username(bad):
    with pytest.raises(ValueError):
        username_key(bad)


@pytest.mark.parametrize("bad", ["", "   ", "a\x00b", "x"*81])
def test_reject_bad_nickname(bad):
    with pytest.raises(ValueError):
        display_name(bad)


@pytest.mark.parametrize("bad", ["", " " * 8, "a" * 7, "a" * 129, "x\x00" * 6])
def test_reject_bad_password(bad):
    with pytest.raises(ValueError):
        check_password(bad, bad)
    with pytest.raises(ValueError):
        check_password(new_token(), new_token())


def test_only_digest_is_sent_to_sql():
    conn = MagicMock()
    token = Accounts._issue(conn, 4)
    stmt, values = conn.execute.call_args.args
    assert "pj2.issue_session" in stmt and token not in stmt
    assert values == (4, sha256(token.encode()).digest(), LIFETIME)
    assert token not in values and LIFETIME == 8*3600
    assert session_digest("") is None and session_digest("?" * 43) is None


def test_registration_issue_failure_reaches_same_transaction():
    conn = MagicMock()
    identity, registered = MagicMock(), MagicMock()
    identity.fetchone.return_value = dict(actor="pj2_auth_writer", login="pj2_auth_writer",
                                          db="new_douban_test")
    registered.fetchone.return_value = {"uid": 123}
    failure = psycopg.OperationalError("test interruption")
    conn.execute.side_effect = [identity, registered, failure]
    with pytest.raises(psycopg.OperationalError):
        Accounts(conn, None).register("tester", "测试", new_token())
    conn.transaction.assert_called_once_with()
    statements = [call.args[0] for call in conn.execute.call_args_list]
    assert "pj2.register_account" in statements[1] and "pj2.issue_session" in statements[2]
    assert conn.transaction.return_value.__exit__.call_args.args[1] is failure
    conn.commit.assert_not_called()


def test_wrong_password_never_requests_a_session():
    conn = MagicMock()
    identity, account = MagicMock(), MagicMock()
    identity.fetchone.return_value = dict(actor="pj2_auth_writer", login="pj2_auth_writer",
                                          db="new_douban_test")
    account.fetchone.return_value = dict(uid=321, ph=HASHER.hash(new_token()))
    conn.execute.side_effect = [identity, account]
    with pytest.raises(InvalidLogin):
        Accounts(conn, None).login("tester", new_token())
    assert conn.execute.call_count == 2
    assert "pj2.login_lookup" in conn.execute.call_args.args[0]


@pytest.mark.parametrize("wrong", ["db", "instance", "release", "marker", "roles", "actor", "login",
                                    "address", "port", "version", "replica", "owner"])
def test_reject_unapproved_pg_target(wrong):
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = s4_db.EXPECTED | {"roles": 2, wrong: "wrong"}
    with pytest.raises(RuntimeError, match="wrong_target"):
        s4_db.guard(conn)
    assert conn.execute.call_count == 1


def test_refuse_elevated_runtime_role():
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {"actor": "postgres", "login": "postgres",
                                                       "db": "new_douban_test"}
    with pytest.raises(ConnectionError):
        Accounts(conn, conn).profile(b"0"*32)
    assert conn.execute.call_count == 1


def test_throttle_window(monkeypatch):
    budget = FormLimit()
    monkeypatch.setattr("app.security.monotonic", lambda: 10)
    assert all(budget.allow() for _ in range(20))
    assert not budget.allow()
    monkeypatch.setattr("app.security.monotonic", lambda: 71)
    assert budget.allow()


def browser(store):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url=ORIGIN,
                             headers={"Origin": ORIGIN})


def proof(response):
    return re.search(r'name="csrf" value="([a-f0-9]+)"', response.text)[1]


@pytest.mark.anyio
async def test_guest_and_auth_form():
    store = MagicMock()
    secret = new_token()
    store.register.return_value = new_token()
    async with browser(store) as client:
        assert (await client.get("/me")).headers["location"] == "/login"
        assert (await client.get("/logout")).status_code == 405
        page = await client.get("/register")
        form = dict(username="ＡＢ C", nickname="<script>alert(1)</script>", password=secret,
                    confirm=secret, csrf=proof(page))
        failed = await client.post("/register", data=form)
        assert failed.status_code == 400 and secret not in failed.text
        assert "<script>alert" not in failed.text and "&lt;script&gt;" in failed.text
        form["username"] = "ＡＢＣ"
        assert (await client.post("/register", data=form | {"confirm": "different"})).status_code == 400
        store.register.assert_not_called()
        result = await client.post("/register", data=form)
        assert result.status_code == 303 and result.headers["location"] == "/me"
        store.register.assert_called_once_with("abc", form["nickname"], secret)
        cookie = result.headers["set-cookie"].lower()
        assert "httponly" in cookie and "max-age=28800" in cookie and "samesite=lax" in cookie
        assert "domain=" not in cookie and secret not in result.text


@pytest.mark.anyio
async def test_cross_site_and_malformed_post():
    store = MagicMock()
    async with browser(store) as c:
        form = dict(username="甲", password=new_token(), csrf=proof(await c.get("/login")))
        for change, code in [({"csrf":"bad"},403), ({"user_id":"2"},400), ({"csrf": "非英文"},403)]:
            assert (await c.post("/login", data=form | change)).status_code == code
        assert (await c.post("/login", data=form, headers={"Origin":"https://example.invalid"})).status_code == 403
        assert (await c.post("/register", data=form)).status_code == 403
        assert (await c.post("/login", data=form | {"username":"x"*17000})).status_code == 413
        assert (await c.post("/login", json=form)).status_code == 415
        assert (await c.get("/login", headers={"Host":"example.invalid"})).status_code == 400
        store.login.assert_not_called()
        store.register.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("error,code", [(DuplicateUser,409), (InvalidLogin,401),
                                          (psycopg.OperationalError,503), (ConnectionError,503)])
async def test_no_sensitive_error_output(error, code):
    store = MagicMock()
    password = new_token()
    details = "sensitive-backend-detail"
    data = dict(username="甲", password=password)
    if code == 409:
        path = "/register"
        store.register.side_effect = error(details)
        data.update(nickname="甲", confirm=password)
    else:
        path = "/login"
        store.login.side_effect = error(details)
    async with browser(store) as c:
        data["csrf"] = proof(await c.get(path))
        result = await c.post(path, data=data)
        assert result.status_code == code and password not in result.text and details not in result.text
        assert SESSION not in c.cookies and result.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_profile_ownership_and_logout_binding():
    store = MagicMock()
    store.profile.return_value = (
        {"nickname":"<本人>", "registered_at":datetime.now(timezone.utc)},
        [{"title":"我的记录", "body":"<短评>", "status":"done", "stars":4}],
        [{"name":"测试豆列", "description":"<说明>", "size":1, "created_at":datetime.now(timezone.utc)}])
    async with browser(store) as c:
        raw = new_token()
        c.cookies.set(SESSION, raw, domain="127.0.0.1", path="/")
        page = await c.get("/me?user_id=777")
        assert page.status_code == 200 and "&lt;本人&gt;" in page.text and "&lt;短评&gt;" in page.text
        assert "★★★★" in page.text and raw not in page.text
        store.profile.assert_called_once_with(session_digest(raw))
        assert "测试豆列" in (await c.get("/me?tab=lists")).text
        assert (await c.get("/me?tab=other")).status_code == 400
        c.cookies.set(SESSION, new_token(), domain="127.0.0.1", path="/")
        data = dict(csrf=proof(page), scope="all")
        assert (await c.post("/logout", data=data)).status_code == 403
        store.logout.assert_not_called()
        store.profile.side_effect = InvalidSession
        expired = await c.get("/me")
        assert expired.headers["location"] == "/login?notice=expired" and SESSION not in c.cookies

def test_connection_diagnostic_does_not_echo_driver_details():
    from psycopg import OperationalError
    from scripts.run_s4 import connection_hint

    for detail, expected in [
        ("password authentication failed", "authentication"),
        ("密码认证失败", "authentication"),
        ("用户 password 认证 失败", "authentication"),
        ("password ...", "password"),
        ("pg_hba.conf", "access_rule"),
        ("connection refused", "refused"),
        ("timeout", "timeout"),
        ("unknown", "connection"),
    ]:
        code, hint = connection_hint(OperationalError(detail + " private_detail"))
        assert code == expected and "private_detail" not in hint
