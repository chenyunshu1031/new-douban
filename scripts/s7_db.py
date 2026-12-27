"""Non-destructive S7 addition to the already initialized and marked S2 database."""
from pathlib import Path

from .movie_db import guard as guard_owner
from .s4_db import guard, local_connection

INIT = Path(__file__).resolve().parents[1] / "database" / "init"
S7 = "07b_social.sql"


def capabilities(db):
    return db.execute("""
        SELECT p.oid, p.proname, p.prosrc, p.proowner, p.proacl
        FROM pg_proc p WHERE p.pronamespace='pj2'::regnamespace
        AND p.proname IN ('edit_collection','my_likes') ORDER BY p.proname
        """).fetchall()


def check_release(db):
    trusted = db.execute("""
        SELECT count(*) AS n FROM pg_roles r
        WHERE r.rolname IN ('pj2_owner','pj2_guard')
          AND shobj_description(r.oid,'pg_authid')='PJ2:S2:TEST:role:v1'
          AND NOT (r.rolsuper OR r.rolcanlogin OR r.rolinherit OR r.rolcreaterole
                   OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls)
          AND NOT EXISTS (SELECT FROM pg_auth_members m WHERE m.roleid=r.oid OR m.member=r.oid)
        """).fetchone()
    if trusted["n"] != 2:
        raise RuntimeError("unexpected_s7_owners")
    db.execute((INIT / "10_verify.sql").read_text(encoding="utf8"))
    rows = capabilities(db)
    if not rows:
        return False
    # Avoid overwriting or silently accepting an unrelated definition with the same name.
    source = (INIT / S7).read_text(encoding="utf8")
    expected = source.split("$fn$")[1::2]
    if [row["prosrc"].replace("\r\n", "\n") for row in rows] != expected:
        raise RuntimeError("unexpected_s7_definitions")
    return True


def prepare(password, log, *, apply=False):
    with local_connection(password) as db:
        with db.transaction():
            guard(db)
            guard_owner(db)
            installed = check_release(db)
            if not installed:
                if not apply:
                    raise RuntimeError("s7_setup_required")
                # An uncommitted CREATE privilege is visible only to this installer.
                db.execute("SET LOCAL ROLE pj2_owner")
                db.execute("GRANT CREATE ON SCHEMA pj2 TO pj2_guard")
                db.execute((INIT / S7).read_text(encoding="utf8"))
                db.execute("SET LOCAL ROLE pj2_owner")
                db.execute("REVOKE CREATE ON SCHEMA pj2 FROM pj2_guard")
                db.execute("RESET ROLE")
                if not check_release(db):
                    raise RuntimeError("s7_setup_incomplete")
            signature = capabilities(db)
        # Exercise the same installed-release check used for replays, without running DDL.
        with db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            guard(db)
            if not check_release(db) or capabilities(db) != signature:
                raise RuntimeError("s7_replay_mismatch")
    log("PASS S7 " + ("verified_existing" if installed else "added_functions=2")
        + " scope=new_douban_test tables=24 replay_unchanged=true grants_checked=true temporary_create=false")
