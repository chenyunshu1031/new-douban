"""Offline checks only. No PostgreSQL service, migrations or real credentials."""
from pathlib import Path
import re
import sys
from unittest.mock import MagicMock

import psycopg
import pytest

from scripts import check_postgres as check


DB = Path(__file__).resolve().parents[1] / "database"
INIT = DB / "init"


def read(path):
    return path.read_text(encoding="utf-8")


def test_single_transaction_and_replay_boundary():
    entry = read(DB / "schema.sql")
    before, rest = entry.split(r"\if :fresh")
    fresh, rest = rest.split(r"\else")
    replay, end = rest.split(r"\endif", 1)
    assert all(term in before for term in (
        "ON_ERROR_STOP on", "shobj_description", "inet_server_addr()", "inet_server_port()",
        "session_user", "server_version_num", "pg_advisory_xact_lock", "to_regnamespace",
    ))
    assert r"\ir" not in replay and "init/10_verify.sql" in end
    paths = [DB / path for path in re.findall(r"\\ir (init/\S+)", entry)]
    assert paths == sorted(INIT.glob("*.sql"))
    assert "SET LOCAL ROLE pj2_owner" in fresh and "SET LOCAL ROLE pj2_guard" in fresh
    chunks = "\n".join(map(read, paths))
    assert not re.search(r"(?im)^\s*(?:COMMIT|BEGIN|ROLLBACK)\s*;", chunks)
    assert not re.search(r"(?i)\b(?:DROP|TRUNCATE|CREATE DATABASE|CREATE ROLE)\s+\w+", chunks)
    assert before.count("BEGIN;") == end.count("COMMIT;") == 1
    # The complete approved DDL, normalized by read_text, excludes the appended nonunique indexes.
    from hashlib import sha256
    current = read(paths[0])
    tables = current[current.index("CREATE TABLE"):current.index("CREATE INDEX")].strip()
    assert sha256(tables.encode("utf-8")).hexdigest() == "3f6e7f5a9abce3fcea9f04f15b087ab9520706c06fbf90cdd1cb397d12d00443"
    assert set(re.findall(r"CREATE TABLE pj2\.(\w+)", tables)) == {
        'works', 'movie_details', 'book_details', 'music_details',
        'creators', 'work_credits', 'tags', 'work_tags',
        'users', 'sessions', 'ratings', 'reviews',
        'review_likes', 'user_work_status', 'collections', 'collection_items',
        'follows', 'sources', 'source_records', 'import_batches',
        'record_observations', 'source_rating_snapshots', 'source_reviews', 'review_observations',
    }
    assert chunks.count("CREATE TABLE pj2.") == 24


def test_title_index_is_partial_nonunique_and_installed_in_both_paths():
    title = read(INIT / "01b_title.sql")
    assert "CREATE INDEX ix_works_title ON pj2.works (title) WHERE state='active';" in title
    assert "UNIQUE" not in title and "EXTENSION" not in title
    assert "ix_work_tags_tag_reverse ON pj2.work_tags (tag_id, work_id)" in read(INIT / "01_tables.sql")
    assert r"\ir init/01b_title.sql" in read(DB / "schema.sql")
    assert '"01b_title"' in read(DB.parent / "scripts/reproduce/install.py")


def test_s2_uses_only_the_marked_test_database_and_closes_temporary_access():
    entry = read(DB / "schema.sql")
    run = read(DB / "s2/run.sql")
    enter = read(DB / "s2/enter.sql")
    leave = read(DB / "s2/leave.sql")
    assert re.findall(r"(?im)^\s*CREATE DATABASE (\w+)", run) == ["new_douban_test"]
    assert re.findall(r"(?m)^\\connect (\w+)", run) == ["new_douban_test"]
    assert run.count(r"\ir ../schema.sql") == run.count(r"\ir fingerprint.sql") == 2
    assert run.index("PJ2_S2_REPEAT_VERIFIED") < run.index(r"\ir verify.sql") < run.index("PJ2_S2_OK")
    assert entry.index("BEGIN;") < entry.index("s2/enter.sql") < entry.index("init/01_tables.sql")
    assert entry.index("init/10_verify.sql") < entry.index("s2/leave.sql") < entry.index("COMMIT;")
    assert "GRANT pj2_owner,pj2_guard TO pj2_migrate;" in enter
    assert "REVOKE pj2_owner,pj2_guard FROM pj2_migrate;" in leave
    assert "REVOKE CREATE ON DATABASE new_douban_test FROM pj2_owner;" in leave
    assert "CREATE ROLE %I NOLOGIN NOINHERIT" in enter
    for script in (run, enter, leave):
        assert not re.search(r"(?im)^\s*(?:DROP|ALTER ROLE|ALTER USER|ALTER SYSTEM)\b", script)
        assert not re.search(r"(?i)\b(?:TO|FROM)\s+pj2_dev\b", script)


def test_s2_probes_are_scoped_and_rolled_back():
    probes = read(DB / "s2/verify.sql")
    before, rest = probes.split("SET LOCAL SESSION AUTHORIZATION pj2_owner;")
    fixtures, after = rest.split("ROLLBACK;")
    assert all(x in before for x in ("BEGIN;", "inet_server_addr()", "new_douban_test",
                                    "PJ2:S2:TEST:v1", "PJ2:24:R2:1", "empty project"))
    for role in ("app", "auth_writer", "ingest", "admin", "migrate"):
        assert f"SET LOCAL SESSION AUTHORIZATION pj2_{role};" in fixtures
    assert "COMMIT;" not in probes and "insufficient_privilege" in fixtures
    assert "Residual fixture rows" in after and "Residual privileges" in after
    assert "AS s2_sequence_before" in before and ":'s2_sequence_before'::jsonb" in after
    assert "PJ2_S2_IDENTITY_SEQUENCES_UNCHANGED" in after
    assert not re.search(r"(?i)\b(?:setval|RESTART|TRUNCATE)\b", probes)


def test_sequence_privilege_check_guards_non_sequence_oids():
    sql = read(INIT / "10_verify.sql")
    assert re.search(
        r"CASE\s+WHEN c\.relnamespace=ns AND c\.relkind='S'\s+THEN has_sequence_privilege\(",
        sql,
    )


def test_role_boundaries_and_definer_paths():
    sql = "\n".join(read(p) for p in sorted(INIT.glob("*.sql")))
    assert not re.search(r"(?is)\bGRANT\b[^;]*\bTO\s+(?:PUBLIC|pj2_dev)\b", sql)
    assert not re.search(r"(?is)\bGRANT\s+ALL\b",sql)
    grants = re.findall(r"(?is)\bGRANT\s+([^;]+?)\s+TO\s+([^;]+);", sql)
    api = {}
    for spec, roles in grants:
        for role in map(str.strip, roles.split(",")):
            if role not in {"pj2_app", "pj2_auth_writer", "pj2_ingest", "pj2_admin"}:
                continue
            if spec.startswith("EXECUTE ON FUNCTION"):
                api.setdefault(role, set()).update(re.findall(r"pj2\.(\w+)\(", spec))
            elif role != "pj2_admin" and spec != "USAGE ON SCHEMA pj2":
                assert spec.startswith("SELECT ON ")
                assert all(obj.strip().startswith("pj2.v_") for obj in spec[10:].split(","))
    assert api == {
        "pj2_app": {"me","my_records","my_network","my_feed","interact","set_status",
                    "create_collection","delete_collection","collection_item","set_follow",
                    "edit_collection","my_likes"},
        "pj2_auth_writer": {"register_account","issue_session","login_lookup","logout"},
        "pj2_ingest": {"import_work"},
        "pj2_admin": {"visibility"},
    }
    functions = re.findall(r"CREATE FUNCTION pj2\.(\w+)\((.*?)(?=\bAS\s+\$)", sql, re.S)
    for name, header in functions:
        if name not in {"keep_authorship", "lifecycle"}:
            assert "SECURITY DEFINER" in header
            assert re.search(r"SET search_path\s*=\s*pg_catalog,\s*pg_temp", header)
    assert set.union(*api.values()) | {"actor", "new_draft"} <= {n for n, _ in functions}


def test_query_templates_use_only_authorized_objects():
    access = read(INIT / "09_access.sql")
    templates = re.split(r"(?m)^-- (?:Q|I)\d+[ab]? (pj2_\w+):[^\n]*\n",read(DB / "queries.sql"))
    assert len(templates) > 1
    for role, statement in zip(templates[1::2], templates[2::2], strict=True):
        allowed = set()
        for spec, roles in re.findall(r"(?is)\bGRANT\s+([^;]+?)\s+TO\s+([^;]+);",access):
            if role in roles.split(","):
                allowed.update(re.findall(r"pj2\.(\w+)", spec))
        refs = set(re.findall(r"pj2\.(\w+)",statement))
        assert refs and refs <= allowed
        assert not re.search(r"\$\d+", statement)
        assert statement.strip().endswith(";")


@pytest.fixture
def fake_pg(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(check.psycopg, "connect", connect)
    conn = connect.return_value.__enter__.return_value
    row = dict(db=check.DATABASE, actor=check.USER, login=check.USER, address=check.HOST,
               port=check.PORT, version_num=140024, read_only=True)
    conn.execute.return_value.fetchone.return_value = row
    return connect, conn, row


def test_probe_uses_read_only_and_forces_rollback(fake_pg):
    connect, conn, row = fake_pg
    assert check.probe("test-only") == row
    args = connect.call_args.kwargs
    assert args["user"] == "pj2_dev" and args["dbname"] == "postgres"
    assert args["host"] == args["hostaddr"] == "127.0.0.1" and args["port"] == 5432
    assert "default_transaction_read_only=on" in args["options"]
    conn.transaction.assert_called_once_with(force_rollback=True)
    assert [call.args[0] for call in conn.execute.call_args_list] == [
        "SET TRANSACTION READ ONLY", check.CHECK
    ]
    assert check.CHECK.lstrip().startswith("SELECT") and ";" not in check.CHECK


@pytest.mark.parametrize("field,value", [
    ("db","unapproved"), ("actor","unexpected"), ("login","unexpected"),
    ("address","192.0.2.1"), ("port",5433), ("version_num",150000), ("read_only",False),
])
def test_probe_rejects_unexpected_target(fake_pg, field, value):
    _, conn, row = fake_pg
    row[field] = value
    with pytest.raises(ValueError):
        check.probe("test-only")
    conn.transaction.return_value.__exit__.assert_called_once()


def test_probe_never_prints_error_details(fake_pg,monkeypatch,capsys):
    connect, _, _ = fake_pg
    monkeypatch.setattr(sys, "argv", ["check_postgres.py"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(check, "getpass", lambda _: "test-only")
    monkeypatch.setattr(check, "os", MagicMock(environ={}))
    connect.side_effect = psycopg.OperationalError("sensitive-detail")
    assert check.main() == 1
    output = capsys.readouterr().out
    assert "sensitive-detail" not in output and "test-only" not in output


def test_noninteractive_input_and_empty_password_are_rejected(fake_pg,monkeypatch):
    connect, _, _ = fake_pg
    monkeypatch.setattr(sys, "argv", ["check_postgres.py"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert check.main() == 2
    with pytest.raises(ValueError):
        check.probe("")
    connect.assert_not_called()
