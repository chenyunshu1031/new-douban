"""Opt-in two-writer checks on short-lived, uniquely marked S7 rows only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import secrets
from time import monotonic, sleep

from psycopg.errors import UniqueViolation

from app.accounts import Accounts
from app.security import HASHER, new_token, session_digest
from .movie_db import guard as guard_owner
from .s4_db import guard, local_connection
from .verify_s4 import check


@dataclass(frozen=True, repr=False)
class Pair:
    marker: str
    first: int
    second: int
    actor: bytes
    author: bytes
    collection: int
    review: int
    movie: int


def setup(db, movie):
    # Sharing a fixture across writers requires a committed transaction. Neither
    # existing users nor an existing user's session or review may participate.
    marker = "s7_race_" + secrets.token_hex(16)
    encoded = HASHER.hash(new_token())
    with db.transaction():
        guard(db)
        guard_owner(db)
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_auth_writer")
        users, digests = [], []
        for suffix in ("a", "b"):
            uid = db.execute("SELECT pj2.register_account(%s,%s,%s) AS id",
                             (marker + suffix, "并发测试" + suffix, encoded)).fetchone()["id"]
            users.append(uid)
            digests.append(session_digest(Accounts._issue(db, uid)))
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_app")
        cid = db.execute("SELECT pj2.create_collection(%s,%s,%s) AS id",
                         (digests[0], marker, marker)).fetchone()["id"]
        db.execute("SELECT pj2.interact(%s,'review',%s,%s)", (digests[1], movie, marker))
        rid = db.execute("SELECT review_id FROM pj2.my_records(%s) WHERE work_id=%s AND body=%s",
                         (digests[1], movie, marker)).fetchone()["review_id"]
        pair = Pair(marker, *users, *digests, cid, rid, movie)
    return pair


def cleanup(db, pair):
    # Lock and recheck both parent identities *before* any delete. Prevent an
    # unrelated session, item or like from disappearing via ON DELETE CASCADE.
    with db.transaction():
        guard(db)
        guard_owner(db)
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_owner")
        people = [(pair.first, pair.marker + "a", pair.actor),
                  (pair.second, pair.marker + "b", pair.author)]
        for uid, key, digest in people:
            check(db.execute("SELECT 1 FROM pj2.users WHERE user_id=%s AND username_key=%s FOR UPDATE",
                             (uid, key)).fetchone(), "wrong_test_user")
            check(db.execute("SELECT token_digest=%s AS ok FROM pj2.sessions WHERE user_id=%s FOR UPDATE",
                             (digest, uid)).fetchall() == [{"ok": True}], "unexpected_session")
        review = (pair.review, pair.second, pair.movie, pair.marker)
        collection = (pair.collection, pair.first, pair.marker, pair.marker)
        check(db.execute("""SELECT 1 FROM pj2.reviews
              WHERE review_id=%s AND user_id=%s AND work_id=%s AND body=%s FOR UPDATE""",
                         review).fetchone(), "wrong_test_review")
        check(db.execute("""SELECT 1 FROM pj2.collections
              WHERE collection_id=%s AND owner_id=%s AND name=%s AND description=%s FOR UPDATE""",
                         collection).fetchone(), "wrong_test_list")
        db.execute("DELETE FROM pj2.follows WHERE follower_id=%s AND followee_id=%s",
                   (pair.first, pair.second))
        db.execute("DELETE FROM pj2.review_likes WHERE review_id=%s AND user_id=%s",
                   (pair.review, pair.first))
        db.execute("DELETE FROM pj2.collection_items WHERE collection_id=%s AND work_id=%s AND reason=%s",
                   (pair.collection, pair.movie, pair.marker))
        check(not db.execute("SELECT 1 FROM pj2.review_likes WHERE review_id=%s",
                             (pair.review,)).fetchone(), "unrelated_likes")
        check(not db.execute("SELECT 1 FROM pj2.collection_items WHERE collection_id=%s",
                             (pair.collection,)).fetchone(), "unrelated_items")
        check(db.execute("""DELETE FROM pj2.reviews
              WHERE review_id=%s AND user_id=%s AND work_id=%s AND body=%s""", review).rowcount == 1,
              "review_cleanup")
        check(db.execute("""DELETE FROM pj2.collections
              WHERE collection_id=%s AND owner_id=%s AND name=%s AND description=%s""",
                         collection).rowcount == 1, "collection_cleanup")
        for uid, key, digest in people:
            check(db.execute("DELETE FROM pj2.sessions WHERE user_id=%s AND token_digest=%s",
                             (uid, digest)).rowcount == 1, "session_cleanup")
            check(db.execute("DELETE FROM pj2.users WHERE user_id=%s AND username_key=%s",
                             (uid, key)).rowcount == 1, "user_cleanup")


def contend(control, winner, other, statement, args, constraint):
    def write(db):
        guard(db)
        db.execute("SET LOCAL lock_timeout = '5s'")
        db.execute("SET LOCAL SESSION AUTHORIZATION pj2_app")
        db.execute(statement, args)

    def duplicate():
        try:
            with other.transaction():
                write(other)
        except UniqueViolation as exc:
            return exc.sqlstate, exc.diag.constraint_name
        return None

    pids = winner.info.backend_pid, other.info.backend_pid
    check(pids[0] != pids[1], "need_two_writers")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with winner.transaction():
            write(winner)
            competing = pool.submit(duplicate)
            end = monotonic() + 2.5
            while not competing.done() and monotonic() < end:
                if control.execute("SELECT %s=ANY(pg_blocking_pids(%s)) AS waiting",
                                   pids).fetchone()["waiting"]:
                    break
                sleep(.015)
            else:
                raise RuntimeError("lock_wait_not_observed")
        check(competing.result(timeout=8) == ("23505", constraint), "race_wrong_rejection")


def verify_writers(password, movie, log):
    with local_connection(password) as control, local_connection(password) as a, local_connection(password) as b:
        p = setup(control, movie)
        try:
            contend(control, a, b, "SELECT pj2.collection_item(%s,%s,%s,'add',%s)",
                    (p.actor, p.collection, p.movie, p.marker), "pk_collection_items")
            contend(control, a, b, "SELECT pj2.interact(%s,'like',%s,NULL)",
                    (p.actor, p.review), "pk_review_likes")
            contend(control, a, b, "SELECT pj2.set_follow(%s,%s,true)",
                    (p.actor, p.second), "pk_follows")
            with control.transaction():
                guard(control)
                control.execute("SET LOCAL SESSION AUTHORIZATION pj2_owner")
                result = control.execute("""
                    SELECT (SELECT count(*) FROM pj2.collection_items
                            WHERE collection_id=%s AND work_id=%s AND reason=%s) AS items,
                           (SELECT count(*) FROM pj2.review_likes
                            WHERE review_id=%s AND user_id=%s) AS likes,
                           (SELECT count(*) FROM pj2.follows
                            WHERE follower_id=%s AND followee_id=%s) AS follows""",
                    (p.collection, p.movie, p.marker, p.review, p.first, p.first, p.second)).fetchone()
                check(result == dict(items=1, likes=1, follows=1), "race_wrong_count")
            log("PASS pg_writers=2 lock_wait_observed=3 commits=3 duplicates=23505,23505,23505 "
                "collection_item_like_follow_counts=1,1,1")
        finally:
            cleanup(control, p)
            log("PASS removed_marked_fixtures_only=true users=2 sessions=2 collection=1 review=1")
