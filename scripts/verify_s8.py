"""End-to-end tests against new_douban_test. No test data is committed."""
from contextlib import contextmanager
from threading import Lock

from psycopg.types.json import Jsonb

from app.accounts import Accounts
from app.catalog import Filters
from app.security import session_digest
from .movie_db import guard as guard_owner
from .s4_db import guard, local_connection, services
from .verify_s4 import check
from .verify_s5 import compare_catalog, compare_http
from .verify_s6 import constraints, fixtures, interactions, reject
from .verify_s7 import baseline, exercise, web_test


class RollbackAccounts(Accounts):
    """Let both service identities see registrations in one uncommitted test transaction."""
    def __init__(self, db, source_id, *, database="new_douban_test"):
        super().__init__(db, db, source_id, database=database)
        self.serial = Lock()

    @contextmanager
    def _transaction(self, *, auth=False, snapshot=False, lock_session=False):
        # Only the isolated test server uses this adapter. The normal server still
        # owns two separate role-bound sessions. Never share a savepoint across requests.
        with self.serial, self._reader.transaction():
            if auth:
                self._reader.execute("SET LOCAL SESSION AUTHORIZATION pj2_auth_writer")
            with super()._transaction(auth=auth, snapshot=snapshot, lock_session=lock_session) as conn:
                yield conn
            if auth:
                self._reader.execute("SET LOCAL SESSION AUTHORIZATION pj2_app")


def extension(db, store, observer, tokens, log):
    # All synthetic values exist only under the caller's forced rollback.
    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_guard")
    ids = []
    for kind, role, details in (
        ("book", "作者", dict(publisher="合成测试出版社", edition="测试版", pages=128)),
        ("music", "演唱", dict(label_name="合成测试厂牌", medium="CD")),
    ):
        item = dict(work_type=kind, title="S8合成同名作品", synopsis="仅用于回滚测试",
                    release_value="2026-01", details=details, tags=["S8合成", "S8共享"],
                    creators=[dict(name="S8测试" + role, kind="person",
                                   credits=[dict(role=role, position=1)])])
        ids.append(db.execute("SELECT pj2.new_draft(%s) AS id", (Jsonb(item),)).fetchone()["id"])
    book, music = ids
    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_owner")
    reject(db, "23503", "INSERT INTO pj2.music_details(work_id) VALUES(%s)", (book,),
           "fk_music_details_typed")
    reject(db, "23503", "INSERT INTO pj2.book_details(work_id) VALUES(%s)", (music,),
           "fk_book_details_typed")
    reject(db, "23514", "UPDATE pj2.book_details SET pages=0 WHERE work_id=%s", (book,),
           "ck_book_details_pages")
    db.execute("SET CONSTRAINTS ALL IMMEDIATE")
    for kind in ("book", "music"):
        draft = db.execute("""INSERT INTO pj2.works(work_type,title,release_value,synopsis)
            VALUES (%s,'S8合成无详情','2026','回滚测试') RETURNING work_id""", (kind,)).fetchone()
        reject(db, "23503", "UPDATE pj2.works SET state='active' WHERE work_id=%s",
               (draft["work_id"],), "fk_works_" + kind)
    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_admin")
    check(db.execute("UPDATE pj2.works SET state='active' WHERE work_id=ANY(%s::bigint[])",
                     (ids,)).rowcount == 2, "publish_extensions")
    db.execute("SET LOCAL SESSION AUTHORIZATION pj2_app")
    a, b = (session_digest(t) for t in tokens[:2])
    cid = db.execute("SELECT pj2.create_collection(%s,'S8合成混合列表','回滚测试') AS id",
                     (a,)).fetchone()["id"]
    db.execute("SELECT pj2.set_follow(%s,%s,true)",
               (b, db.execute("SELECT user_id FROM pj2.me(%s)", (a,)).fetchone()["user_id"]))
    for key, score in [(book, "5"), (music, "3")]:
        # The web route is movie-only. Exercise the shared database functions directly.
        db.execute("SELECT pj2.set_status(%s,%s,'done')", (a, key))
        db.execute("SELECT pj2.interact(%s,'rate',%s,%s)", (a, key, score))
        db.execute("SELECT pj2.interact(%s,'review',%s,'S8合成短评')", (a, key))
        db.execute("SELECT pj2.collection_item(%s,%s,%s,'add',NULL)", (a, cid, key))
    works = db.execute("""SELECT * FROM pj2.v_catalog WHERE work_id=ANY(%s::bigint[])
                          ORDER BY work_type""", (ids,)).fetchall()
    check(len(works) == 2, "model_cardinality")
    paper, disc = works
    check((paper["work_type"], paper["pages"], paper["medium"], paper["credits"][0]["role"]) ==
          ("book", 128, None, "作者"), "book_details")
    check((disc["work_type"], disc["medium"], disc["pages"], disc["credits"][0]["role"]) ==
          ("music", "CD", None, "演唱"), "music_details")
    for row, score in [(paper, 5), (disc, 3)]:
        check(row["votes"] == row["review_count"] == row[f"s{score}"] == 1 and
              row["mean_score"] == score and set(row["tags"]) == {"S8合成", "S8共享"},
              "shared_statistics")
    check(len(db.execute("SELECT * FROM pj2.my_records(%s) WHERE status='done'", (a,)).fetchall()) == 2,
          "shared_history")
    check(len(db.execute("SELECT * FROM pj2.my_feed(%s,30)", (b,)).fetchall()) == 4,
          "shared_feed")
    check(len(db.execute("SELECT * FROM pj2.v_collections WHERE collection_id=%s", (cid,)).fetchall()) == 2,
          "mixed_list")
    check(store.browse(Filters())["total"] == 10 and not store.browse(Filters(q="S8合成"))["total"]
          and all(r["work_id"] not in ids for r in store.ranking())
          and all(store.movie(k, 1) is None for k in ids), "movie_isolation")
    with observer._transaction(snapshot=True) as conn:
        check(not conn.execute("SELECT 1 FROM pj2.v_catalog WHERE work_id=ANY(%s::bigint[])",
                               (ids,)).fetchone(), "extension_dirty_read")
    log("PASS synthetic_book_music same_title_distinct=true authors_tags=true typed_fk_rejections=2 "
        "missing_detail_rejections=2 pages_check=true scores=5,3 mixed_list=2 feed=4 movies_only=10 observer_hidden=true")


async def verify(password, log, *, edge=False, shots=False):
    with local_connection(password) as db, services(password) as observer:
        before = baseline(db)
        state, rows, _ = before[0]
        log(f"PASS target=new_douban_test PostgreSQL=14.24 accounts={len(state['users'])} movies={len(rows)}")
        try:
            with db.transaction(force_rollback=True):
                guard(db)
                guard_owner(db)
                users, tokens = fixtures(db)
                store = Accounts(None, db, state["source"]["source_id"])
                compare_catalog(store, rows, log)
                await compare_http(store, rows, log)
                await compare_http(store, rows, log, tokens[0])
                constraints(db, rows[0]["work_id"], users[0], session_digest(tokens[0]), log)
                with db.transaction(force_rollback=True):
                    await interactions(db, store, observer, rows, tokens, log)
                await exercise(db, store, observer, users, tokens, rows, log, False, False)
                with db.transaction(force_rollback=True):
                    extension(db, store, observer, tokens, log)
                if edge:
                    log("START Edge fresh accounts via registration forms")
                    journey = RollbackAccounts(db, state["source"]["source_id"])
                    await web_test(journey, [], [], rows, log, shots, journey=True)
        finally:
            check(baseline(db) == before, "s8_snapshot_changed")
            log("PASS force_rollback=true unchanged_counts=24 original_users_sessions_movies=true "
                "original_ratings_reviews_status_lists_likes_follows=true synthetic_residue=0")
    log("PJ2_S8_OK")
