"""Install the same checked SQL modules as schema.sql, on a new S10 cluster only."""
from contextlib import contextmanager, ExitStack

from psycopg import sql

from app.accounts import Accounts
from ..import_top250 import stage, state, check_rows
from ..movie_io import REPO, require
from ..s4_db import AUTH, READER, douban_source
from .cluster import ROLES, DB, RELEASE


def module(db, name):
    db.execute((REPO / "database/init" / (name + ".sql")).read_text(encoding="utf-8-sig"))


def audit(cluster, db):
    cluster.guard(db)
    row = db.execute("""
        SELECT count(*) AS n, bool_and(NOT (rolsuper OR rolcanlogin OR rolinherit OR rolcreaterole
            OR rolcreatedb OR rolreplication OR rolbypassrls)
            AND NOT has_database_privilege(oid,current_database(),'CREATE,TEMP,CONNECT')
            AND NOT EXISTS (SELECT FROM pg_auth_members m WHERE m.roleid=r.oid OR m.member=r.oid)) safe
        FROM pg_roles r WHERE rolname=ANY(%s::name[])""", (list(ROLES),)).fetchone()
    require(row == dict(n=len(ROLES),safe=True), "unexpected role or privilege")
    require(db.execute("""SELECT count(*)=26 AND NOT has_schema_privilege('public','public','CREATE')
        AS ok FROM pg_proc WHERE pronamespace='pj2'::regnamespace""").fetchone()["ok"], "incomplete release")
    module(db, "10_verify")


def install(cluster, db):
    with db.transaction():
        cluster.guard(db)
        db.execute("SELECT pg_advisory_xact_lock(117966,24)")
        require(not db.execute("SELECT to_regnamespace('pj2') ns").fetchone()["ns"], "already installed")
        db.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        db.execute("GRANT CREATE ON DATABASE new_douban_repro TO pj2_owner")
        db.execute("SET LOCAL ROLE pj2_owner")
        db.execute("ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        db.execute("CREATE SCHEMA pj2")
        db.execute("REVOKE ALL ON SCHEMA pj2 FROM PUBLIC")
        db.execute("GRANT USAGE,CREATE ON SCHEMA pj2 TO pj2_guard")
        db.execute("SET LOCAL ROLE pj2_guard")
        db.execute("ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        db.execute("SET LOCAL ROLE pj2_owner")
        for filename in ("01_tables","01b_title","02_internal","03_triggers","04_statistics","05_public"):
            module(db,filename)
        db.execute("SET LOCAL ROLE pj2_guard")
        for filename in ("06_sessions","07_community","07b_social","08_import","09_access"):
            module(db,filename)
        db.execute("SET LOCAL ROLE pj2_owner")
        db.execute("REVOKE CREATE ON SCHEMA pj2 FROM pj2_guard")
        db.execute(sql.SQL("COMMENT ON SCHEMA pj2 IS {}").format(sql.Literal(RELEASE)))
        db.execute("SET LOCAL ROLE NONE")
        db.execute("REVOKE CREATE ON DATABASE new_douban_repro FROM pj2_owner")
        audit(cluster, db)
        indexes = db.execute("""SELECT count(*) AS n,
                bool_and(x.indisvalid AND x.indisready) AS ready,
                array_agg(i.relname ORDER BY i.relname) FILTER
                    (WHERE i.relname IN ('ix_work_tags_tag_reverse','ix_works_title')) AS lookups
            FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
            WHERE i.relnamespace='pj2'::regnamespace""").fetchone()
        require(indexes == dict(n=46, ready=True, lookups=["ix_work_tags_tag_reverse","ix_works_title"]),
                "missing catalog indexes")
    print("PASS schema tables=24 functions=26 views=9 triggers=13 indexes=46 temporary_create=false roles=6 nologin=true")


def import_sample(cluster, db, parts):
    for fresh in (True, False):
        with db.transaction():
            audit(cluster, db)
            before = state(db)
            require(bool(before["mapping"]) != fresh, "unexpected import state")
            after = stage(db, parts, before)
            require(not after["users"], "unexpected user")
            if fresh:
                saved = after
            else:
                require(before == after == saved, "committed replay changed data")
    with db.transaction():
        cluster.guard(db)
        actual = state(db)
        require(actual == saved, "readback mismatch")
        ids, votes = check_rows(db, parts, actual, initial=True)
        query = (REPO/"database/check_movies.sql").read_text(encoding="utf8")
        rows = db.execute(query).fetchall()
        require(len(rows)==10 and {r["条目号"] for r in rows} == set(ids) and votes==0
                and all(r["外部短评数"]==2 for r in rows), "acceptance query mismatch")
    print("PASS T1 sample=real groups=1+9 movies=10 credits=10 directors=9 tags=16 tag_links=32 "
          "external_scores=10 external_reviews=20 local_votes=0 committed_replay=unchanged sql_rows=10")


@contextmanager
def services(cluster, password):
    with ExitStack() as stack:
        handles=[]
        for name in (AUTH,READER):
            conn=stack.enter_context(cluster.connect(password))
            audit(cluster, conn)
            if name==READER:
                source=douban_source(conn)
                require(source is not None, "sample missing")
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(name)))
            ident=conn.execute("""SELECT current_user AS actor,session_user AS login,
                           current_setting('is_superuser') AS elevated,
                           has_function_privilege(current_user,'pj2.issue_session(bigint,bytea,timestamptz)',
                                                  'EXECUTE') AS issue_token,
                           has_function_privilege(current_user,'pj2.me(bytea)','EXECUTE') AS read_account
                        """).fetchone()
            require(ident==dict(actor=name,login=name,elevated="off",issue_token=name==AUTH,
                                read_account=name==READER), "wrong service identity")
            handles.append(conn)
        del password
        yield Accounts(*handles,source_id=source,database=DB)
